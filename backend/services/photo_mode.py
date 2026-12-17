"""v8.31.0 Photo mode: upload a photo of a room or a house, type what you want (stage it, remodel it), pick colors, and get the SAME
space back - walls, windows, doors, floors, ceiling and camera angle where the photo has them. Edit by typing on the result,
optional 'Virtually staged' label (many MLS rules require disclosure), full-resolution copy on request.

Model: Qwen-Image-Edit-2511 (Alibaba Qwen team, Apache-2.0 - commercial use allowed; weights: huggingface.co/Qwen/Qwen-Image-Edit-2511),
run as a RunPod Model API (serverless public endpoint 'qwen-image-edit-2511') on the company's existing RunPod account -
$0.02 per image at setup (Dec 2026; RunPod returns the exact cost with each job and it is saved on the row). No Blender, no
new service sign-up. The photo goes to RunPod inline as a data: URL; RunPod keeps the result at a URL for 7 days and the app
copies it into the database straight away.

Config (Railway variables on contractor-ops-app): RUNPOD_API_KEY (required - a reference to the arch-render-plugin service's
key, same account), PHOTO_MODE_ENDPOINT (optional, default qwen-image-edit-2511), RUNPOD_API_BASE (optional).
_call() and _download() are the only network calls in this module; tests replace them.

Privacy: rows are scoped to the company and the job; a 'tester' login only ever sees the photo edits it made itself, and
company logins never see a tester's (same rule as the v8.30.0 tester work). Nothing here touches passwords or PINs.
"""
from __future__ import annotations
import threading

import base64
import io
import json
import os
import random
import time
import urllib.error
import urllib.request
from datetime import timedelta, datetime, timezone
from typing import Any, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session, defer

from .. import photo_models as pm
from . import operations as ops
from . import photo_quality as pq

MODEL_NAME = "Qwen-Image-Edit-2511"
MODEL_LICENSE = "Apache-2.0"
MODEL_LICENSE_URL = "https://huggingface.co/Qwen/Qwen-Image-Edit-2511"
PROVIDER = "RunPod Model API"
PRICE_PER_IMAGE = 0.02
DRAFT_LONG = 1280            # Mark's rule: 1280x720 (or the photo's own shape at that size) first; full resolution on request
FULL_LONG = 2048           # round 2: uploads are kept up to 2048 px so the full-resolution copy can match the photo size
MIN_SHORT = 384
MAX_UPLOAD = 20 * 1024 * 1024
MAX_INSTR = 1500
TIMEOUT_S = 15 * 60
TERMINAL = ("succeeded", "failed")
HTTP_TIMEOUT = 60

MODES = {
    "stage": {"label": "Virtual staging (empty room)", "label_text": "Virtually staged",
              "placeholder": "e.g. modern furniture, gray sofa, light oak coffee table, wool rug, warm light"},
    "remodel": {"label": "Remodel a room (kitchen, bath, living)", "label_text": "Virtually remodeled",
                "placeholder": "e.g. white shaker cabinets, quartz counters, subway tile backsplash, LVP floor"},
    "exterior": {"label": "House exterior (paint, roof, landscaping)", "label_text": "Virtually remodeled",
                 "placeholder": "e.g. sage green siding, white trim, black front door, fresh mulch beds"},
}
AREAS = {
    "stage": ["Sofa / upholstery", "Accent pillows & throws", "Rug", "Wood furniture", "Wall paint", "Curtains"],
    "remodel": ["Cabinets", "Island", "Countertops", "Backsplash", "Floor", "Wall paint", "Hardware & fixtures", "Ceiling"],
    "exterior": ["Siding / body", "Trim", "Front door", "Shutters", "Roof", "Accent", "Porch floor"],
}
COLORS = [  # name, hex - common, widely available colors (names are descriptive; hex is approximate)
    ("Pure white", "#F4F2EC"), ("Alabaster", "#EDEAE0"), ("Agreeable gray", "#D1CBC1"), ("Repose gray", "#C2BFB8"),
    ("Greige", "#B8AE9C"), ("Warm beige", "#D8C7A8"), ("Light gray", "#C9CBCB"), ("Charcoal", "#3D3F41"),
    ("Iron black", "#222222"), ("Navy", "#26344A"), ("Slate blue", "#5C708A"), ("Coastal blue", "#8FB3C9"),
    ("Sea glass", "#A9C8BC"), ("Sage green", "#9CAF88"), ("Olive", "#6B6B3D"), ("Hunter green", "#2F4B3A"),
    ("Terracotta", "#B5654A"), ("Brick red", "#8E3B2F"), ("Mustard", "#C9A13B"), ("Blush", "#D9B3A8"),
    ("Natural oak", "#B88A57"), ("Walnut", "#5E3F2A"), ("Weathered wood", "#8C7B6B"), ("Brushed brass", "#B59A5B"),
    ("Matte black metal", "#1E1E1E"), ("Brushed nickel", "#A7A9A6"), ("White marble", "#ECEAE6"), ("Gray quartz", "#B9B8B4"),
]

# Prompts stay SHORT on purpose: in Dec 15-16 tests a long "keep everything / do not crop or zoom" preamble made
# Qwen-Image-Edit re-imagine the whole room (zoomed out, taller windows) while a one-line keep clause preserved it.
# Dec 16 tests on the empty curved living room: naming things that are NOT in the photo ("ceiling", "doors") made the model
# zoom out to show them, and furniture got put over the radiator unless the radiator was named. So the keep clause lists only
# the basics plus what the user says must stay, and the room type is named.
TEMPLATES = {
    "stage": "Virtually stage this empty {room} with {what}. {colors}Keep the walls, windows, trim, floor{keep} and the camera angle exactly as they are.",
    "remodel": "Remodel this {room}: {what}. {colors}Keep the room layout, walls, windows{keep} and the camera angle exactly as they are.",
    "exterior": ("Update this house exterior: {what}. {colors}Keep the house shape, roofline, windows, doors, porch, trees, yard{keep} "
                 "and the camera angle exactly as they are."),
}
# Round 2: staging hints by room type (short, and they only name furniture, never parts of the room that might not be there)
STAGE_HINTS = {
    "living room": " Arrange the seating as a conversation area with a rug under it, at a realistic scale.",
    "family room": " Arrange the seating as a conversation area with a rug under it, at a realistic scale.",
    "bedroom": " Put a bed with a headboard as the main piece, with nightstands, at a realistic scale.",
    "dining room": " Put a dining table with chairs on a rug, at a realistic scale.",
    "office": " Put a desk with a chair and a small bookcase, at a realistic scale.",
    "kitchen": " Keep it a working kitchen; add only small decor such as bar stools, a bowl of fruit or a plant.",
    "bathroom": " Add only towels, a bath mat, a plant and simple decor; keep every fixture.",
}
STAGE_TAIL = " Place the furniture on the floor without covering or removing{keep_and}."
# Round 2: Mark's landscaping rules, added only when the instructions mention landscaping / yard / beds
LANDSCAPE_WORDS = ("landscap", "mulch", "shrub", "plant", "bed", "yard", "lawn", "garden", "bush", "hedge", "turf", "curb appeal")
LANDSCAPE_RULES = (" Landscaping: dense healthy green turf, beds of dark textured bark, natural mixed plantings of shrubs, "
                   "grasses and perennials in varied sizes; no round trimmed boxwood balls, no fence, no string lights.")
PAINT_RULE = " Make each picked color clearly visible and true to its name on that surface."
# Round 5: protect windows when a door color is picked
DOOR_KEEP_WINDOWS = (" Only recolor a door that is already a door in the photo. Every window stays a window with the same glass, "
                     "muntins and frame: do not turn any window into a door, and do not add sidelights or a door where the photo "
                     "has a window. If no front door is visible, leave the openings as they are.")
DOOR_KEEP_WINDOWS_RETRY = (" The last try replaced a window with a door. Keep that window exactly as in the photo (same glass panes "
                           "and muntins, no door slab) and paint only the existing door.")
ROOMS = {"stage": ["living room", "bedroom", "dining room", "family room", "office", "kitchen", "bathroom", "room"],
         "remodel": ["kitchen", "bathroom", "living room", "bedroom", "dining room", "laundry room", "room"],
         "exterior": []}
DEFAULT_WHAT = {"stage": "modern, neutral furniture and decor that fit the room", "remodel": "update the finishes in a current, neutral style",
                "exterior": "fresh paint and tidy landscaping"}
REVISION = "{what}. Keep everything else in the photo exactly the same, including the camera angle."
STRUCTURE_OK = 0.55          # structure check (see structure_score); below this a first draft is retried with a new seed
MAX_ATTEMPTS = 3             # first try + up to 2 retries (worst case 3 x $0.02); the best-scoring picture is kept
NO_KEY = ("Photo mode is not connected. In Railway open contractor-ops-app > Variables and add RUNPOD_API_KEY (a reference "
          "to the arch-render-plugin service's RUNPOD_API_KEY). Nothing was sent.")


class PhotoModeError(ops.ServiceError):
    status_code = 502


class NotConfigured(ops.ServiceError):
    status_code = 503


class Forbidden(ops.ServiceError):
    status_code = 403


# --------------------------------------------------------------------------- config / network
def endpoint() -> str:
    return (os.environ.get("PHOTO_MODE_ENDPOINT") or "qwen-image-edit-2511").strip()


def api_base() -> str:
    return (os.environ.get("RUNPOD_API_BASE") or "https://api.runpod.ai/v2").rstrip("/")


def configured() -> bool:
    return bool(os.environ.get("RUNPOD_API_KEY"))


def _call(method: str, path: str, payload: Optional[dict] = None) -> dict:
    """One HTTP call to the RunPod Model API. The key comes only from the environment and is never logged or returned."""
    if method == "POST" and path == "run":
        from .try_guest import GUEST as _G, shrink_photo_body as _shrink   # v8.71.0: free-try guests get preview size only
        if _G.get():
            payload = _shrink(payload)
    headers = {"Authorization": "Bearer " + os.environ.get("RUNPOD_API_KEY", ""), "User-Agent": "contractor-ops-photo-mode"}
    data = None
    if payload is not None:
        data, headers["Content-Type"] = json.dumps(payload).encode("utf-8"), "application/json"
    req = urllib.request.Request(f"{api_base()}/{endpoint()}/{path}", data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as resp:
            return json.loads(resp.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            raise PhotoModeError("RunPod did not accept the key (RUNPOD_API_KEY) - check it in Railway") from None
        try:
            detail = exc.read().decode("utf-8", "replace")[:300]
        except Exception:
            detail = exc.reason
        raise PhotoModeError(f"RunPod answered {exc.code}: {detail}") from None
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise PhotoModeError(f"Could not reach RunPod: {getattr(exc, 'reason', exc)}") from None
    except ValueError:
        raise PhotoModeError("RunPod sent an unreadable reply") from None


def _download(url: str) -> bytes:
    if not url.startswith("https://"):
        raise PhotoModeError("RunPod returned an unexpected picture address")
    req = urllib.request.Request(url, headers={"User-Agent": "contractor-ops-photo-mode"})
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            return resp.read()
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise PhotoModeError(f"Could not fetch the finished picture: {getattr(exc, 'reason', exc)}") from None


# --------------------------------------------------------------------------- pictures
def _pil():
    from PIL import Image, ImageOps
    return Image, ImageOps


def read_photo(data: bytes) -> "Any":
    """Open an uploaded photo: checks it is a real picture, turns it upright (phone EXIF), RGB, at most FULL_LONG px."""
    Image, ImageOps = _pil()
    if not data:
        raise ops.ValidationError("Choose a photo of the room or the house")
    if len(data) > MAX_UPLOAD:
        raise ops.ValidationError("That photo is too big (max 20 MB)")
    try:
        im = Image.open(io.BytesIO(data))
        im.load()
    except Exception:
        raise ops.ValidationError("That file isn't a picture the app can read - use a JPG, PNG or WEBP photo "
                                  "(on an iPhone, set Camera > Formats > Most Compatible)") from None
    im = ImageOps.exif_transpose(im).convert("RGB")
    if min(im.size) < 256:
        raise ops.ValidationError("That photo is too small - use one at least 256 pixels on each side")
    if max(im.size) > FULL_LONG:
        s = FULL_LONG / max(im.size)
        im = im.resize((round(im.width * s), round(im.height * s)), Image.LANCZOS)
    return im


def target_size(w: int, h: int, long_side: int = DRAFT_LONG) -> tuple[int, int]:
    """The photo's own shape with the long side at long_side, both sides multiples of 16 (16:9 -> exactly 1280x720)."""
    long_side = min(long_side, max(w, h)) if long_side > DRAFT_LONG else long_side
    if w >= h:
        tw, th = long_side, long_side * h / w
    else:
        tw, th = long_side * w / h, long_side
    r16 = lambda v: max(MIN_SHORT, int(round(v / 16.0)) * 16)
    return r16(tw), r16(th)


def jpeg(im, quality: int = 92) -> bytes:
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=quality, optimize=True)
    return buf.getvalue()


def data_url(data: bytes) -> str:
    return "data:image/jpeg;base64," + base64.b64encode(data).decode("ascii")


def add_label(data: bytes, text: str = "Virtually staged") -> bytes:
    """Draw the disclosure label bottom-left (white text on a dark translucent band)."""
    Image, _ = _pil()
    from PIL import ImageDraw, ImageFont
    im = Image.open(io.BytesIO(data)).convert("RGB")
    size = max(14, round(im.height * 0.034))
    try:
        font = ImageFont.load_default(size=size)
    except TypeError:                      # Pillow < 10.1
        font = ImageFont.load_default()
    over = Image.new("RGBA", im.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(over)
    x0, y0, x1, y1 = d.textbbox((0, 0), text, font=font)
    pad = max(6, size // 2)
    bx, by = pad, im.height - (y1 - y0) - 3 * pad
    d.rounded_rectangle([bx, by, bx + (x1 - x0) + 2 * pad, by + (y1 - y0) + 2 * pad], radius=pad // 2, fill=(0, 0, 0, 150))
    d.text((bx + pad - x0, by + pad - y0), text, font=font, fill=(255, 255, 255, 235))
    return jpeg(Image.alpha_composite(im.convert("RGBA"), over).convert("RGB"), 92)


# --------------------------------------------------------------------------- prompt
def clean_colors(colors: Any, mode: str) -> list[dict]:
    if colors in (None, "", []):
        return []
    if isinstance(colors, str):
        try:
            colors = json.loads(colors)
        except ValueError:
            raise ops.ValidationError("colors must be a list of {area, name, hex}") from None
    if not isinstance(colors, list) or len(colors) > 10:
        raise ops.ValidationError("Pick at most 10 colors")
    out = []
    for c in colors:
        if not isinstance(c, dict):
            continue
        area = str(c.get("area") or "").strip()[:40]
        name = str(c.get("name") or "").strip()[:40]
        hx = str(c.get("hex") or "").strip()
        if hx and not (len(hx) == 7 and hx[0] == "#" and all(ch in "0123456789abcdefABCDEF" for ch in hx[1:])):
            raise ops.ValidationError(f"{hx[:12]} isn't a color code like #9CAF88")
        if area and (name or hx):
            out.append({"area": area, "name": name, "hex": hx.upper()})
    return out


def _colors_text(colors: list[dict]) -> str:
    if not colors:
        return ""
    return "Colors: " + "; ".join(f"{c['area'].lower()} {c['name'].lower() if c['name'] else 'color ' + c['hex']}" for c in colors) + ". "


def _keep_text(keep: str) -> str:
    items = [k.strip() for k in (keep or "").replace(";", ",").split(",") if k.strip()][:8]
    return "".join(", the " + k if not k.lower().startswith(("the ", "a ", "an ")) else ", " + k for k in items)


def _keep_and(keep: str) -> str:
    items = [k.strip() for k in (keep or "").replace(";", ",").split(",") if k.strip()][:8]
    items = [k if k.lower().startswith(("the ", "a ", "an ")) else "the " + k for k in items]
    if not items:
        return " anything that is already there"
    return " " + (items[0] if len(items) == 1 else ", ".join(items[:-1]) + " or " + items[-1])


def build_prompt(mode: str, instructions: str, colors: list[dict], revision: Optional[str] = None, room: str = "",
                 keep: str = "", strong_color: bool = False,
                 door_retry: bool = False) -> str:
    if revision is not None:
        t = revision.strip().rstrip(".")
        return REVISION.format(what=t[:1].upper() + t[1:])
    what = instructions.strip().rstrip(".") or DEFAULT_WHAT[mode]
    rm = (room or "").strip().lower() or ("room" if mode != "exterior" else "")
    kt = _keep_text(keep)
    cols = colors
    if strong_color:   # color retry: name the hex codes too, and ask for a clear change
        cols = [dict(c, name=((c.get("name") or "") + " " + (c.get("hex") or "")).strip()) for c in colors]
    out = TEMPLATES[mode].format(what=what, colors=_colors_text(cols), room=rm, keep=kt)
    if mode == "stage":
        out += STAGE_HINTS.get(rm, "") + (STAGE_TAIL.format(keep_and=_keep_and(keep)) if kt else "")
    if mode == "exterior":
        low = (instructions or "").lower()
        if any(w in low for w in LANDSCAPE_WORDS):
            out += LANDSCAPE_RULES
        if any((c.get("area") or "").lower() in pq.COLOR_AREAS for c in colors):
            out += PAINT_RULE
            if strong_color:
                out += " Repaint fully, covering the old color completely."
        if any("door" in (c.get("area") or "").lower() for c in colors):
            # round 5: a door color made the model turn the bungalow's porch window into a (navy) door on every try
            out += DOOR_KEEP_WINDOWS
            if door_retry:
                out += DOOR_KEEP_WINDOWS_RETRY
    return out


def structure_score(before: bytes, after: bytes) -> float:
    """Did the camera view and the room's shell stay put? Normalized correlation of the blurred brightness of the top half of
    both pictures (walls, windows, ceiling / roofline - where staging and most remodels add little), at 128 px wide.
    Dec 2026 samples: kept structure scored 0.73-0.97, re-framed results (zoomed out, rebuilt room) 0.27-0.47."""
    Image, _ = _pil()
    from PIL import ImageFilter
    a = Image.open(io.BytesIO(before)).convert("L")
    w, h = 128, max(16, round(a.height * 128 / a.width))
    def band(im):
        im = im.resize((w, h), Image.BILINEAR).filter(ImageFilter.GaussianBlur(2))
        px = list(im.tobytes())
        y0, y1, x0, x1 = int(h * 0.05), int(h * 0.5), int(w * 0.1), int(w * 0.9)
        return [px[y * w + x] for y in range(y0, y1) for x in range(x0, x1)]
    A, B = band(a), band(Image.open(io.BytesIO(after)).convert("L"))
    n = len(A)
    ma, mb = sum(A) / n, sum(B) / n
    num = sum((x - ma) * (y - mb) for x, y in zip(A, B))
    da = sum((x - ma) ** 2 for x in A)
    db = sum((y - mb) ** 2 for y in B)
    return round(num / (da * db) ** 0.5, 3) if da and db else 0.0


# --------------------------------------------------------------------------- access
def _is_tester(p) -> bool:
    return getattr(p, "role", "") == "tester"


def _tf():
    try:
        from . import tester_feedback      # v8.30.0 tester work (caps, private projects); absent on older builds
        return tester_feedback
    except ImportError:
        return None


def _scope(q, p):
    q = q.where(pm.PhotoEdit.company_id == p.company_id, pm.PhotoEdit.discarded.is_(False))
    if _is_tester(p):
        return q.where(pm.PhotoEdit.created_by_user_id == p.user_id)
    return q.where(pm.PhotoEdit.created_by_role != "tester")


def _get(db: Session, p, edit_id: int) -> pm.PhotoEdit:
    row = db.scalar(_scope(select(pm.PhotoEdit), p).where(pm.PhotoEdit.id == int(edit_id)))
    if row is None:
        raise ops.NotFoundError("That photo edit isn't there (or isn't yours)")
    return row


def _job(db: Session, p, job_id) -> Any:
    try:
        jid = int(job_id)
    except (TypeError, ValueError):
        raise ops.ValidationError("Pick the job or project first") from None
    job = ops.get_job(db, p.company_id, jid)
    tf = _tf()
    if tf and hasattr(tf, "check_job_access"):
        tf.check_job_access(db, p, job.id)
    return job


def _cap_and_count(db: Session, p, row_id: Optional[int] = None) -> None:
    tf = _tf()
    if not tf:
        return
    if row_id is None:
        if hasattr(tf, "check_cap"):
            tf.check_cap(db, p)
        return
    if hasattr(tf, "record_usage"):
        try:
            tf.record_usage(db, p, "photo", row_id)
        except Exception:
            tf.record_usage(db, p, "draft", row_id)     # older kind list: count it as a draft so the monthly cap still holds


# --------------------------------------------------------------------------- serialize
def pipeline_status(r: pm.PhotoEdit) -> dict:
    """Round 7: which automatic steps ran on this edit, each with outcome and cost, plus a plain-words note."""
    ch = r.checks if isinstance(r.checks, dict) else {}
    steps = []
    att = r.attempts or 1
    if r.stage == "full":
        steps.append({"step": "full resolution", "outcome": r.full_method or "upscale", "cost_usd": r.cost_usd or 0.0})
        return {"steps": steps, "note": ""}
    draft_cost = round(PRICE_PER_IMAGE * att, 4) if r.cost_usd else 0.0
    steps.append({"step": "draft", "outcome": ("kept the best of " + str(att) + " tries") if att > 1 else "first try",
                  "tries": att, "cost_usd": PRICE_PER_IMAGE if r.cost_usd else 0.0})
    if att > 1:
        steps.append({"step": "retries", "outcome": ch.get("retry_stopped") and ("stopped: " + str(ch.get("retry_stopped"))) or (str(att - 1) + (" retries" if att > 2 else " retry")),
                      "cost_usd": round(PRICE_PER_IMAGE * (att - 1), 4) if r.cost_usd else 0.0})
    oc = ch.get("openings")
    if isinstance(oc, dict):
        out = "passed" if (oc.get("ok") and not ch.get("issues_before_restore")) else "flagged: " + "; ".join(ch.get("issues_before_restore") or ch.get("issues") or [])
        if oc.get("lost_unconfirmed"):
            out += " (a possible missing opening was re-checked close up and found still there)"
        steps.append({"step": "window/door check", "outcome": out, "cost_usd": 0.0})
    lp = ch.get("landscape_pass")
    if lp:
        steps.append({"step": "landscaping pass", "outcome": lp, "cost_usd": PRICE_PER_IMAGE if lp in ("done", "rejected (beds changed the house)") else 0.0})
    sp = ch.get("shrub_pass")
    if sp:
        n = 1 + (1 if ch.get("shrub_pass_2") else 0)
        steps.append({"step": "round-shrub pass", "outcome": sp + (("; second pass: " + str(ch.get("shrub_pass_2"))) if ch.get("shrub_pass_2") else ""),
                      "cost_usd": round(PRICE_PER_IMAGE * (1 if sp in ("done", "rejected") else 0) + PRICE_PER_IMAGE * (1 if ch.get("shrub_pass_2") in ("done", "rejected") else 0), 4)})
    npnt = ch.get("neutral_paint")
    if isinstance(npnt, dict):
        if npnt.get("applied"):
            out = "applied: siding moved to " + str(npnt.get("name") or "the picked color") + " (off by " + str(npnt.get("de_before")) + " before, " + str(npnt.get("de_after")) + " after)"
        else:
            out = "not needed" if not npnt.get("note") and npnt.get("de_before") is not None else "skipped: " + str(npnt.get("note") or "unknown")
        steps.append({"step": "paint pass", "outcome": out, "cost_usd": 0.0})
    rs = ch.get("openings_restored")
    if rs:
        steps.append({"step": "opening restore", "outcome": rs, "cost_usd": 0.0})
        steps.append({"step": "re-check after restore", "outcome": ("passed" if isinstance(oc, dict) and not oc.get("lost") and not any(x.get("from") == "window" and x.get("to") == "door" for x in oc.get("changed") or []) else "still flagged") + (" (other notes: " + "; ".join(ch.get("issues") or []) + ")" if ch.get("issues") else "") if "restored" in str(rs) else ("failed - the opening still does not match your photo" if ch.get("opening_warning") else "not needed"), "cost_usd": 0.0})
    notes = []
    if att > 1:
        notes.append("retried the edit to keep the house and camera the same")
    if lp == "done":
        notes.append("redid the planting beds with mixed Gulf Coast plants")
    if sp == "done" or ch.get("shrub_pass_2") == "done":
        notes.append("replaced leftover round shrubs with natural plantings")
    if isinstance(npnt, dict) and npnt.get("applied"):
        notes.append("adjusted the siding to match the " + str(npnt.get("name") or "picked") + " color")
    nn = ch.get("new_openings")
    if isinstance(nn, dict):
        steps.append({"step": "new openings", "outcome": str(len(nn.get("restored") or [])) + " of " + str(len(nn.get("found") or []))
                      + " new window-like rectangles put back from your photo", "boxes": nn.get("found"),
                      "attempts": nn.get("attempts"), "cost_usd": 0.0})
    if ch.get("restore_attempts"):
        steps.append({"step": "restore attempts", "outcome": "; ".join(
            "#" + str(a.get("attempt")) + " " + str(a.get("source")) + " box " + json.dumps(a.get("boxes")) + " match " + json.dumps(a.get("match")) + " -> " + str(a.get("outcome"))
            for a in ch["restore_attempts"]), "attempts": ch["restore_attempts"], "cost_usd": 0.0})
    if rs and "restored" in str(rs):
        notes.append("put back a window or door from your photo")
    note = ("What we fixed automatically: " + ", ".join(notes) + ".") if notes else ""
    if ch.get("opening_warning"):
        warn = [i for i in (ch.get("issues") or []) if "may have changed" in i]
        note = (note + " " if note else "") + (warn[0][0].upper() + warn[0][1:] + "." if warn else "A window or door may have changed. Try again or use the earlier draft.")
    return {"steps": steps, "note": note}

def serialize(r: pm.PhotoEdit) -> dict:
    return {"id": r.id, "job_id": r.job_id, "root_id": r.root_id or r.id, "parent_id": r.parent_id, "stage": r.stage,
            "mode": r.mode, "mode_label": MODES.get(r.mode, {}).get("label", r.mode), "instructions": r.instructions,
            "room": r.room or "", "keep": r.keep or "",
            "colors": r.colors or [], "label": bool(r.label), "label_text": r.label_text, "status": r.status, "error": r.error,
            "width": r.width, "height": r.height, "cost_usd": r.cost_usd, "seconds": r.seconds, "model": r.model,
            "structure_score": r.structure_score, "structure_ok": None if r.structure_score is None else r.structure_score >= STRUCTURE_OK,
            "attempts": r.attempts or 1, "full_method": r.full_method,
            "issues": ((r.checks or {}).get("issues") if isinstance(r.checks, dict) else None),
            "openings": ((r.checks or {}).get("openings") if isinstance(r.checks, dict) else None),
            "color_check": ((r.checks or {}).get("color") if isinstance(r.checks, dict) else None),
            "landscape_pass": ((r.checks or {}).get("landscape_pass") if isinstance(r.checks, dict) else None),
            "neutral_paint": ((r.checks or {}).get("neutral_paint") if isinstance(r.checks, dict) else None),
            "pipeline": pipeline_status(r),
            "opening_warning": bool(isinstance(r.checks, dict) and r.checks.get("opening_warning")),
            "restore_attempts": ((r.checks or {}).get("restore_attempts") if isinstance(r.checks, dict) else None),
            "photo_id": r.photo_id, "created_by": r.created_by,
            "created_at": r.created_at.isoformat() if r.created_at else None,
            "finished_at": r.finished_at.isoformat() if r.finished_at else None,
            "image_url": f"/v1/photo-mode/edits/{r.id}/image" if r.status == "succeeded" else None,
            "before_url": f"/v1/photo-mode/edits/{r.id}/image?before=1"}


def options() -> dict:
    return {"configured": configured(), "model": MODEL_NAME, "license": MODEL_LICENSE, "license_url": MODEL_LICENSE_URL,
            "provider": PROVIDER, "price_per_image_usd": PRICE_PER_IMAGE, "draft_long_side": DRAFT_LONG, "full_long_side": 2048, "full_method": "upscale of the approved draft (Real-ESRGAN x4v3, BSD-3-Clause)",
            "reader": "grok" if pq.grok_available() else None,
            "modes": [{"key": k, **v} for k, v in MODES.items()], "areas": AREAS, "rooms": ROOMS,
            "colors": [{"name": n, "hex": h} for n, h in COLORS],
            "notes": ["The model keeps the room's structure; check windows, doors and trim before you send a picture to a client.",
                      "Many MLS rules require virtually staged photos to be labeled - turn on the label for listing photos."]}


# --------------------------------------------------------------------------- create / poll
def _submit(row: pm.PhotoEdit, input_jpeg: bytes) -> None:
    body = {"input": {"prompt": row.prompt, "images": [data_url(input_jpeg)], "size": f"{row.width}*{row.height}",
                      "seed": row.seed, "output_format": "jpeg"}}
    from .try_guest import GUEST as _G, shrink_photo_body as _shrink   # v8.71.0: free-try guests get preview size only
    if _G.get():
        body = _shrink(body)
    res = _call("POST", "run", body)
    sid = str(res.get("id") or "")
    if not sid:
        raise PhotoModeError("RunPod did not start the job")
    row.service_job_id, row.status = sid[:120], ("running" if res.get("status") == "IN_PROGRESS" else "queued")
    if res.get("status") == "COMPLETED":           # a very fast reply can already carry the result
        _finish(row, res)


def _need_key() -> None:
    if not configured():
        raise NotConfigured(NO_KEY)


def _new_row(db: Session, p, actor: str, *, job_id: int, mode: str, instructions: str, colors: list, prompt: str, seed: int,
             label: bool, label_text: str, w: int, h: int, stage: str, root_id=None, parent_id=None) -> pm.PhotoEdit:
    row = pm.PhotoEdit(company_id=p.company_id, job_id=job_id, root_id=root_id, parent_id=parent_id, stage=stage, mode=mode,
                       instructions=instructions, colors=colors, prompt=prompt, seed=seed, label=label, label_text=label_text,
                       model=MODEL_NAME, status="queued", width=w, height=h, created_by_user_id=p.user_id,
                       created_by_role=(getattr(p, "role", "") or "")[:20], created_by=(actor or p.display_name or "")[:120])
    db.add(row)
    db.flush()
    return row


def analyze(photo: bytes) -> dict:
    """Round 2: pre-fill the 'must stay' field and room type from the photo (Grok reads it)."""
    im = read_photo(photo)
    if not pq.grok_available():
        return {"available": False, "keep": "", "room": "", "fixed_features": [], "openings": []}
    r = pq.read_features(jpeg(im, 88))
    if r is None:
        return {"available": False, "keep": "", "room": "", "fixed_features": [], "openings": []}
    return {"available": True, "keep": ", ".join(r["fixed_features"]), **r}


DEDUPE_SECONDS = 120
_START_LOCKS: dict = {}
_START_LOCKS_GUARD = threading.Lock()


def _start_key(p, job_id, photo: bytes, mode, instructions, colors, room, keep, request_id) -> str:
    """Round 8: key for one start request. A client request id wins; otherwise the same user, job, photo and settings."""
    import hashlib
    who = str(getattr(p, "user_id", None)) + ":" + str(getattr(p, "company_id", None))
    h = hashlib.sha256()
    for part in (who, str(job_id), mode, instructions, json.dumps(colors, sort_keys=True), room, keep):
        h.update(str(part).encode() + b"|")
    h.update(photo or b"")
    return "same:" + h.hexdigest()[:32]


def _rid_key(p, request_id) -> Optional[str]:
    import hashlib
    rid = str(request_id or "").strip()[:80]
    if not rid:
        return None
    who = str(getattr(p, "user_id", None)) + ":" + str(getattr(p, "company_id", None))
    return "rid:" + hashlib.sha256((who + "|" + rid).encode()).hexdigest()[:32]


def _find_duplicate(db: Session, p, key: str):
    since = datetime.now(timezone.utc) - timedelta(seconds=DEDUPE_SECONDS)
    q = select(pm.PhotoEdit).where(pm.PhotoEdit.company_id == p.company_id, pm.PhotoEdit.created_by_user_id == getattr(p, "user_id", None),
                                  pm.PhotoEdit.parent_id.is_(None), pm.PhotoEdit.stage == "draft", pm.PhotoEdit.discarded.is_(False))
    q = q.options(defer(pm.PhotoEdit.image_bytes), defer(pm.PhotoEdit.input_bytes), defer(pm.PhotoEdit.original_bytes))
    for r in db.scalars(q.order_by(pm.PhotoEdit.id.desc()).limit(40)):
        ch = r.checks if isinstance(r.checks, dict) else {}
        if key not in (ch.get("start_key"), ch.get("rid_key")):
            continue
        ts = r.created_at
        if ts is not None and ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        if ts is None or ts >= since:
            return r
    return None

def start(db: Session, p, actor: str, channel: str, *, job_id, photo: bytes, mode: str, instructions: str = "", colors: Any = None,
          label: Any = None, seed: Any = None, room: str = "", keep: str = "", request_id: Any = None) -> dict:
    _need_key()
    job = _job(db, p, job_id)
    mode = (mode or "stage").strip().lower()
    if mode not in MODES:
        raise ops.ValidationError("Pick what to do: " + ", ".join(MODES))
    instructions = (instructions or "").strip()
    if len(instructions) > MAX_INSTR:
        raise ops.ValidationError(f"Instructions are too long (max {MAX_INSTR} characters)")
    cols = clean_colors(colors, mode)
    room = (room or "").strip().lower()[:40]
    if room and ROOMS[mode] and room not in ROOMS[mode]:
        raise ops.ValidationError("Pick the room from the list")
    keep = (keep or "").strip()[:300]
    key = _start_key(p, job.id, photo, mode, instructions, cols, room, keep, None)
    rid_key = _rid_key(p, request_id)
    with _START_LOCKS_GUARD:
        lock = _START_LOCKS.setdefault(key, threading.Lock())
    with lock:                                   # round 8: a repeated start waits for the first one, then gets that edit
        dup = (_find_duplicate(db, p, rid_key) if rid_key else None) or _find_duplicate(db, p, key)
        if dup is not None:
            out = serialize(dup)
            out["duplicate_of"] = dup.id
            return out
        return _start_new(db, p, actor, channel, job=job, photo=photo, mode=mode, instructions=instructions, cols=cols,
                          label=label, seed=seed, room=room, keep=keep, key=key, rid_key=rid_key)


def _start_new(db: Session, p, actor: str, channel: str, *, job, photo: bytes, mode: str, instructions: str, cols, label: Any,
               seed: Any, room: str, keep: str, key: str, rid_key: Optional[str] = None) -> dict:
    im = read_photo(photo)
    reading = pq.read_features(jpeg(im, 88)) if pq.grok_available() else None
    auto_keep = False
    if reading:
        if not keep and reading["fixed_features"]:
            keep, auto_keep = ", ".join(reading["fixed_features"])[:300], True
        if not room and reading.get("room") in ROOMS[mode]:
            room = reading["room"]
    _cap_and_count(db, p)
    w, h = target_size(*im.size)
    original = jpeg(im, 92)
    sd = int(seed) if str(seed or "").strip().lstrip("-").isdigit() else random.randint(1, 2_000_000_000)
    lab = str(label).lower() in ("1", "true", "yes", "on") if label is not None else mode == "stage"
    row = _new_row(db, p, actor, job_id=job.id, mode=mode, instructions=instructions, colors=cols,
                   prompt=build_prompt(mode, instructions, cols, room=room, keep=keep), seed=sd, label=lab, label_text=MODES[mode]["label_text"],
                   w=w, h=h, stage="draft")
    row.root_id, row.original_bytes, row.input_bytes = row.id, original, original
    row.room, row.keep = room, keep
    row.checks = dict({"reading": reading, "auto_keep": auto_keep} if reading else {}, start_key=key, **({"rid_key": rid_key} if rid_key else {}))
    _submit(row, original)
    _cap_and_count(db, p, row.id)
    ops.audit(db, p.company_id, "photo_mode.start", "photo_edit", row.id, actor, channel,
              {"job_id": job.id, "mode": mode, "size": f"{w}x{h}"})
    db.commit()
    return serialize(row)


def revise(db: Session, p, actor: str, channel: str, edit_id: int, changes: str) -> dict:
    """Edit by typing: a NEW draft made from this draft's finished picture with only the typed change."""
    _need_key()
    parent = _get(db, p, edit_id)
    changes = (changes or "").strip()
    if not changes:
        raise ops.ValidationError("Type the change you want, e.g. 'make the sofa navy' or 'remove the plant'")
    if len(changes) > MAX_INSTR:
        raise ops.ValidationError(f"That change is too long (max {MAX_INSTR} characters)")
    if parent.status != "succeeded" or parent.stage != "draft":
        raise ops.ConflictError("Wait for this picture to finish first (changes are made on a finished draft)")
    _job(db, p, parent.job_id)
    _cap_and_count(db, p)
    src = db.scalar(select(pm.PhotoEdit.image_bytes).where(pm.PhotoEdit.id == parent.id))
    row = _new_row(db, p, actor, job_id=parent.job_id, mode=parent.mode, instructions=changes, colors=parent.colors or [],
                   prompt=build_prompt(parent.mode, "", [], revision=changes), seed=parent.seed, label=parent.label,
                   label_text=parent.label_text, w=parent.width, h=parent.height, stage="draft",
                   root_id=parent.root_id or parent.id, parent_id=parent.id)
    row.input_bytes, row.room, row.keep = src, parent.room, parent.keep
    if _reading(parent):
        row.checks = {"reading": _reading(parent)}
    _submit(row, src)
    _cap_and_count(db, p, row.id)
    ops.audit(db, p.company_id, "photo_mode.revise", "photo_edit", row.id, actor, channel, {"from": parent.id})
    db.commit()
    return serialize(row)


def full_resolution(db: Session, p, actor: str, channel: str, edit_id: int) -> dict:
    """Round 2: full-resolution copy of a finished draft, made by UPSCALING the approved draft (Real-ESRGAN x4v3, BSD-3,
    on this server's CPU) to the photo's own size, at most 2048 px on the long side. The draft is not re-generated, so the
    full-resolution picture is the same picture, only sharper. Costs no RunPod image."""
    d = _get(db, p, edit_id)
    if d.stage != "draft" or d.status != "succeeded":
        raise ops.ConflictError("Full resolution is made from a finished draft")
    have = db.scalar(_scope(select(pm.PhotoEdit), p).where(pm.PhotoEdit.parent_id == d.id, pm.PhotoEdit.stage == "full",
                                                         pm.PhotoEdit.status != "failed"))
    if have is not None:
        return serialize(have)
    Image, _ = _pil()
    root = db.get(pm.PhotoEdit, d.root_id or d.id)
    orig = db.scalar(select(pm.PhotoEdit.original_bytes).where(pm.PhotoEdit.id == root.id))
    ow, oh = Image.open(io.BytesIO(orig)).size
    long_side = max(DRAFT_LONG, min(2048, max(ow, oh)))
    if ow >= oh:
        w, h = long_side, round(long_side * oh / ow)
    else:
        w, h = round(long_side * ow / oh), long_side
    if max(w, h) <= max(d.width or 0, d.height or 0):
        w, h = (d.width or 1280) * 3 // 2, (d.height or 960) * 3 // 2      # small upload: still give a sharper copy
    draft = db.scalar(select(pm.PhotoEdit.image_bytes).where(pm.PhotoEdit.id == d.id))
    t0 = time.time()
    method = "upscale"
    try:
        pic = pq.upscale(draft, w, h) if pq.upscaler_available() else pq.lanczos_upscale(draft, w, h)
        if not pq.upscaler_available():
            method = "lanczos"
    except Exception:
        pic, method = pq.lanczos_upscale(draft, w, h), "lanczos"
    row = _new_row(db, p, actor, job_id=d.job_id, mode=d.mode, instructions=d.instructions, colors=d.colors or [],
                   prompt=d.prompt, seed=d.seed, label=d.label, label_text=d.label_text, w=w, h=h, stage="full",
                   root_id=d.root_id or d.id, parent_id=d.id)
    row.room, row.keep, row.input_bytes = d.room, d.keep, draft
    row.image_bytes, row.full_method, row.model = pic, method, ("Real-ESRGAN general x4v3" if method == "upscale" else "Lanczos")
    row.cost_usd, row.seconds = 0.0, round(time.time() - t0, 1)
    try:
        row.structure_score = structure_score(draft, pic)
    except Exception:
        pass
    row.status, row.finished_at = "succeeded", datetime.now(timezone.utc)
    ops.audit(db, p.company_id, "photo_mode.full", "photo_edit", row.id, actor, channel, {"from": d.id, "size": f"{w}x{h}", "method": method})
    db.commit()
    return serialize(row)


def _reading(row: pm.PhotoEdit) -> Optional[dict]:
    c = row.checks or {}
    return c.get("reading") if isinstance(c, dict) else None


def evaluate(row: pm.PhotoEdit, pic: bytes, prev: Optional[dict]) -> tuple[float, dict]:
    """All quality checks for one result. rank: lower is better (issues weigh more than the structure score)."""
    checks: dict = {"reading": _reading(row)} if _reading(row) else {}
    issues: list[str] = []
    try:
        score = structure_score(row.input_bytes, pic)
    except Exception:
        score = 0.0
    checks["structure"] = score
    if score < STRUCTURE_OK:
        issues.append("the camera view or the room shape changed")
    first = row.stage == "draft" and not row.parent_id
    reading = _reading(row)
    if first and reading and reading.get("openings"):
        # round 3: Grok compares the windows and doors directly; the box-matching check (often misplaced boxes) is the fallback
        oc = (prev or {}).get("openings_compare")
        if oc is None:
            oc = pq.compare_openings(row.input_bytes, pic)
        res_open = None
        if oc is not None:
            checks["openings_compare"] = oc
        else:
            res_open = (prev or {}).get("result_openings")
            if res_open is None:
                res_open = pq.read_result_openings(pic, row.input_bytes)
            if res_open is not None:
                oc = pq.openings_check(row.input_bytes, pic, reading["openings"], res_open["openings"])
        if oc is not None and oc.get("lost") and oc.get("method") == "compare" and "lost_unconfirmed" not in oc:
            # round 4: a second look at each flagged missing opening; warn only when both checks agree
            confirmed = pq.zoom_confirm_missing(row.input_bytes, pic, oc["lost"])
            if confirmed is None:
                confirmed = pq.confirm_missing(row.input_bytes, pic, oc["lost"])
            if confirmed is not None:
                oc = dict(oc)
                oc["lost_unconfirmed"] = [x for x in oc["lost"] if x not in confirmed]
                oc["lost"] = confirmed
                oc["ok"] = not oc["lost"] and not oc["changed"] and not oc["new"]
        if oc is not None:
            if (oc.get("camera_changed") or (res_open or {}).get("camera_changed")) and score < STRUCTURE_OK + 0.15:
                issues.append("the camera angle changed")
            for x in oc["lost"]:
                issues.append(f"a {x['type']} disappeared" + (f" ({x['where']})" if x.get("where") else ""))
            for x in oc["changed"]:
                issues.append(f"a {x['from']} became a {x['to']}" + (f" ({x['where']})" if x.get("where") else ""))
            for x in oc["new"]:
                issues.append(f"a new {x['type']} appeared" + (f" ({x['where']})" if x.get("where") else ""))
            checks["openings"] = oc
            if res_open is not None:
                checks["result_openings"] = res_open
    if row.mode == "exterior" and row.colors:
        cc = pq.color_check(pic, row.input_bytes, row.colors)
        if cc:
            checks["color"] = cc
            for x in cc:
                if not x["ok"]:
                    issues.append(f"the {x['area'].lower()} color {x['name'] or x['hex']} is weak")
    checks["issues"] = issues
    rank = score - 0.5 * len(issues)
    return rank, checks


def _wants_landscape(row: pm.PhotoEdit) -> bool:
    return row.mode == "exterior" and any(w in (row.instructions or "").lower() for w in LANDSCAPE_WORDS)


LANDSCAPE_PASS_PROMPT = (
    "Change only the landscaping in the planting beds and borders of this house. Fill the beds with natural mixed Gulf Coast "
    "plantings: pink muhly grass, dwarf palmetto, burgundy loropetalum, native ornamental grasses and a few low shrubs of "
    "different heights and shapes, with dark brown textured bark mulch showing between them. No round trimmed boxwood balls, "
    "no red or orange dyed mulch, no thick mulch beds with only a few small plants, no fence, no string lights. Keep the house, "
    "siding color, windows, doors, porch, roof, lawn, walkway, steps, trees, sky and camera angle exactly the same."
)


SHRUB_PASS_PROMPT = (
    "Change only the round trimmed shrubs in this yard. Replace each round clipped ball or rounded mound of shrub with "
    "natural loose plantings: ornamental grasses, pink muhly grass, dwarf palmetto and small mixed shrubs with irregular shapes, "
    "with dark brown textured bark mulch around them. No round balls, no trimmed globes. Keep the house, siding color, windows, "
    "doors, porch, roof, lawn, walkway, steps, trees, sky and camera angle exactly the same."
)

def _neutral_pass(row: pm.PhotoEdit, pic: bytes, checks: dict) -> bytes:
    """Round 3: near-neutral siding colors (greige, light gray, off-white) - measure the siding in Lab against the swatch and
    move the siding mask onto it when it is off."""
    if row.mode != "exterior" or not row.colors or not any(
            (c.get("area") or "").strip().lower() in ("siding / body", "siding", "body") and c.get("hex") and pq.is_neutral(c["hex"])
            for c in row.colors):
        return pic
    try:
        regions = checks.get("regions") or pq.find_regions(pic)
        if regions:
            checks["regions"] = regions
        new, info = pq.neutral_paint_pass(pic, row.colors, regions)
        if info:
            checks["neutral_paint"] = info
        return new or pic
    except Exception:
        return pic


def _remove_new_openings(row: pm.PhotoEdit, checks: dict) -> None:
    """Round 10: window-like rectangles that appeared where the original photo has plain wall or a dark porch (the right side
    of the porch on the bungalow) are replaced with the original pixels, and kept only if the pixel check confirms it."""
    if not (row.stage == "draft" and not row.parent_id) or not row.image_bytes or not row.input_bytes:
        return
    if checks.get("new_openings_checked"):
        return
    checks["new_openings_checked"] = True
    try:
        excl = list(checks.get("restore_boxes") or [])
        # round 11: a sidelight or edge of an opening that was flagged as changed belongs to that opening, not a new
        # opening in the siding (edit 31: the right sidelight of the new porch door was flagged beside the front door)
        flagged = bool(excl) or bool(checks.get("openings_restored"))
        oc0 = checks.get("openings")
        flagged = flagged or (isinstance(oc0, dict) and bool(oc0.get("changed") or oc0.get("lost")))
        if flagged and not excl:
            # round 12: the restore never located the opening; locate the porch opening from the middle of the facade so
            # the door's own sidelights are not taken for a new opening
            loc = pq.locate_original_opening(row.input_bytes, [0.36, 0.40, 0.64, 0.70])
            if loc:
                excl.append(loc)
        if flagged:
            for b in list(excl):
                loc = pq.locate_original_opening(row.input_bytes, b)
                if loc:
                    excl.append(loc)
        boxes = pq.find_new_openings(row.input_bytes, row.image_bytes, excl)
    except Exception:
        boxes = []
    if not boxes:
        checks["new_openings"] = "none found"
        return
    # Round 14: warn-only. The check cannot yet tell real new doors from an open porch reliably (live edits 37 and 38
    # had real new doors on the right porch that it missed, while edits 31 and 36 were false alarms), so it never
    # changes the picture; it only adds a warning.
    issues = list(checks.get('issues') or [])
    msg = 'a new window or door may have appeared - check against your photo'
    if msg not in issues:
        issues.append(msg)
    checks['issues'] = issues
    checks['new_openings'] = {'found': boxes, 'restored': [], 'mode': 'warn only'}
    return
    kept, log = [], []
    cur = row.image_bytes
    for b in boxes:
        try:
            trial = pq.restore_openings(row.input_bytes, cur, [b])
            before = pq.opening_match(row.input_bytes, cur, b)
            after = pq.opening_match(row.input_bytes, trial, b)
            ok = after is not None and after >= pq.OPENING_MATCH_MIN and (before is None or after >= before + 0.05)
            ok = ok and structure_score(row.input_bytes, trial) >= STRUCTURE_OK
        except Exception:
            before, after, ok, trial = None, None, False, cur
        log.append({"box": b, "match_before": before, "match_after": after, "outcome": "restored" if ok else "not confirmed"})
        if ok:
            cur = trial
            kept.append(b)
    row.image_bytes = cur
    checks["new_openings"] = {"found": boxes, "restored": kept, "attempts": log}
    if kept:
        issues = [i for i in (checks.get("issues") or []) if not i.startswith("a new ")]
        checks["issues"] = issues
        oc = checks.get("openings")
        if isinstance(oc, dict) and oc.get("new"):
            checks["openings"] = dict(oc, new_removed=oc.get("new"), new=[])


def _verify_openings_final(row: pm.PhotoEdit, checks: dict) -> None:
    """Round 9: last look at the finished picture. If an opening was flagged as turned into a door or missing, the spot Grok
    located must match the original photo (edge match). Otherwise say so honestly instead of reporting success."""
    boxes = checks.get("restore_boxes") or []
    if not boxes or not row.image_bytes or not row.input_bytes:
        return
    try:
        scores = [pq.opening_match(row.input_bytes, row.image_bytes, b) for b in boxes]
    except Exception:
        return
    checks["opening_match_final"] = scores
    # round 12: a restored window that is a little larger or shifted scores low on edges; pass it if its window grid is kept
    verdicts = [pq.opening_ok_final(row.input_bytes, row.image_bytes, b) for b in boxes]
    checks["opening_final"] = [{"edge": v[1], "grid_kept": v[2], "ok": v[0]} for v in verdicts]
    if any(not v[0] for v in verdicts):
        if "restored" in str(checks.get("openings_restored") or ""):
            checks["openings_restored"] = "not confirmed (final picture does not match the photo)"
        checks["opening_warning"] = True
        issues = list(checks.get("issues") or [])
        msg = "a window or door may have changed - try again or use the earlier draft"
        if not any("may have changed" in i for i in issues):
            issues.append(msg)
        checks["issues"] = issues

_PRE_RESTORE: dict = {}


def _debug_snapshot(row: pm.PhotoEdit, checks: dict, name: str) -> None:
    """Round 16: save in-between pictures for debugging when PHOTO_MODE_DEBUG_DIR is set (edit 38: the restore said
    'restored' but the saved picture still had the porch doors, and no in-between picture was kept). Never raises."""
    d = (os.environ.get("PHOTO_MODE_DEBUG_DIR") or "").strip()
    if not d or not row.image_bytes:
        return
    try:
        folder = os.path.join(d, "edit-%s" % row.id)
        os.makedirs(folder, exist_ok=True)
        n = len([x for x in os.listdir(folder) if x.endswith(".jpg")]) + 1
        f = os.path.join(folder, "%02d-%s.jpg" % (n, name))
        open(f, "wb").write(row.image_bytes)
        checks.setdefault("debug_snapshots", []).append(os.path.basename(f))
    except Exception:
        pass


def _restore_at_end(row: pm.PhotoEdit, checks: dict, where: str) -> None:
    """Round 16: the opening restore runs once, after the landscaping and round-shrub passes (edit 38: a restore done on
    the draft before those passes said 'restored' with match 0.947, but the saved final picture still had the porch doors).
    If the final check still fails, restore once more from the current picture, and keep that only if the final check
    passes afterwards."""
    _debug_snapshot(row, checks, where + "-before-restore")
    _restore_openings(row, checks)
    _remove_new_openings(row, checks)
    _verify_openings_final(row, checks)
    _debug_snapshot(row, checks, where + "-after-restore")
    if not checks.get("opening_warning") or checks.get("restore_end_retry") or not row.image_bytes:
        return
    if not (checks.get("restore_boxes") or checks.get("openings_restored")):
        return
    checks["restore_end_retry"] = True
    before_img = row.image_bytes
    before_checks = dict(checks)
    for k in ("openings_restored", "opening_warning", "new_openings_checked"):
        checks.pop(k, None)
    oc = checks.get("openings")
    if isinstance(oc, dict) and not (oc.get("changed") or oc.get("lost")):
        prev = checks.get("issues_before_restore") or []
        if any("became a door" in i or "disappeared" in i for i in prev):
            checks["openings"] = dict(oc, method="compare", changed=[{"from": "window", "to": "door",
                                                                      "where": "center porch"}])
    _PRE_RESTORE.pop(row.id, None)
    _restore_openings(row, checks)
    if checks.get("openings_restored") in (None, "tried") and checks.get("restore_boxes"):
        # the openings check no longer names the opening: paste the photo back over the box used before
        try:
            fixed = pq.restore_openings(row.input_bytes, row.image_bytes, list(checks["restore_boxes"]))
            row.image_bytes = fixed
            checks["openings_restored"] = "end retry"
            checks.setdefault("restore_attempts", []).append({"attempt": len(checks.get("restore_attempts") or []) + 1,
                                                            "source": "end retry, earlier box", "boxes": checks["restore_boxes"],
                                                            "match": [pq.opening_match(row.input_bytes, fixed, b) for b in checks["restore_boxes"]],
                                                            "outcome": "restored"})
        except Exception:
            pass
    _remove_new_openings(row, checks)
    _verify_openings_final(row, checks)
    _debug_snapshot(row, checks, where + "-after-end-retry")
    if checks.get("opening_warning"):
        # the end retry did not pass the final check: keep the picture and result from before the retry
        row.image_bytes = before_img
        kept = dict(before_checks)
        kept["restore_end_retry"] = "tried, not confirmed"
        checks.clear()
        checks.update(kept)
    else:
        checks["restore_end_retry"] = "restored"
        checks["issues"] = [i for i in (checks.get("issues") or []) if "may have changed" not in i]


def _retry_restore(row: pm.PhotoEdit, checks: dict, items: list) -> bool:
    """Round 10: the restore failed the pixel check. Try up to 2 other boxes around the Grok box, checking pixels each time."""
    boxes0 = checks.get("restore_boxes") or []
    base = _PRE_RESTORE.get(row.id)
    if not boxes0 or base is None:
        return False
    for name, cb in pq.candidate_boxes(boxes0[0], row.input_bytes)[:2]:
        trial = [cb] + list(boxes0[1:])
        try:
            fixed = pq.restore_openings(row.input_bytes, base, trial)
        except Exception:
            continue
        scores = [pq.opening_match(row.input_bytes, fixed, b) for b in trial]
        before = [pq.opening_match(row.input_bytes, base, b) for b in trial]
        ok = all(m is not None and m >= pq.OPENING_MATCH_MIN for m in scores)
        ok = ok and all(b is None or m >= b + 0.05 for m, b in zip(scores, before))
        ok = ok and structure_score(row.input_bytes, fixed) >= STRUCTURE_OK
        attempts = checks.setdefault("restore_attempts", [])
        attempts.append({"attempt": len(attempts) + 1, "source": name, "boxes": trial, "match": scores,
                         "outcome": "restored" if ok else "not confirmed"})
        if ok:
            row.image_bytes = fixed
            checks["restore_boxes"] = trial
            checks["openings_restored"] = str(len(trial)) + " restored (retry: " + name + ")"
            checks.pop("opening_warning", None)
            checks["issues"] = [i for i in (checks.get("issues") or []) if "may have changed" not in i
                                and not i.startswith("a window became a door")]
            return True
    return False

def _restore_openings(row: pm.PhotoEdit, checks: dict) -> None:
    """Round 6: when the openings check still says a window became a door, or a window/door is (confirmed) missing, paste the
    original opening back from the source photo (Grok-located box, feathered, edge matched to the new paint) and re-check."""
    if not (row.stage == "draft" and not row.parent_id) or checks.get("openings_restored") or not row.image_bytes:
        return
    oc = checks.get("openings")
    if not isinstance(oc, dict) or oc.get("method") != "compare":
        return
    items, kinds = [], []
    for x in oc.get("changed") or []:
        if x.get("from") == "window" and x.get("to") == "door":
            items.append(f"window at {x.get('where') or 'unknown place'} that became a door")
            kinds.append(("changed", x))
    for x in oc.get("lost") or []:
        items.append(f"{x.get('type') or 'opening'} at {x.get('where') or 'unknown place'} that is missing")
        kinds.append(("lost", x))
    if not items:
        return
    checks["openings_restored"] = "tried"
    _PRE_RESTORE[row.id] = row.image_bytes
    try:
        boxes = pq.locate_changed(row.input_bytes, row.image_bytes, items)
        use = [b for b in (boxes or []) if b]
        checks["restore_boxes"] = use
        if not use:
            checks["openings_restored"] = "not located"
            return
        fixed = pq.restore_openings(row.input_bytes, row.image_bytes, use)
        if structure_score(row.input_bytes, fixed) < STRUCTURE_OK:
            checks["openings_restored"] = "rejected"
            return
        oc2 = pq.compare_openings(row.input_bytes, fixed)
        if oc2 is not None and oc2.get("lost"):
            confirmed = pq.zoom_confirm_missing(row.input_bytes, fixed, oc2["lost"])
            if confirmed is None:
                confirmed = pq.confirm_missing(row.input_bytes, fixed, oc2["lost"])
            if confirmed is not None:
                oc2 = dict(oc2, lost_unconfirmed=[x for x in oc2["lost"] if x not in confirmed], lost=confirmed)
                oc2["ok"] = not oc2["lost"] and not oc2["changed"] and not oc2["new"]
        before_n = len(items)
        after_n = None
        if oc2 is not None:
            after_n = sum(1 for x in oc2.get("changed") or [] if x.get("from") == "window" and x.get("to") == "door") + len(oc2.get("lost") or [])
        # round 9: pixel check. Each restored box must look like the original photo again, and better than before.
        matches = []
        for b in use:
            matches.append({"after": pq.opening_match(row.input_bytes, fixed, b),
                            "before": pq.opening_match(row.input_bytes, row.image_bytes, b)})
        checks["opening_match"] = matches
        pixel_bad = any(m["after"] is not None and (m["after"] < pq.OPENING_MATCH_MIN
                        or (m["before"] is not None and m["after"] < m["before"] + 0.05)) for m in matches)
        grok_bad = oc2 is not None and after_n >= before_n   # round 9: if Grok is unavailable, the pixel check decides
        if grok_bad or pixel_bad:
            pixel_high = bool(matches) and all(m["after"] is not None and m["after"] >= pq.OPENING_MATCH_MIN for m in matches)
            if pixel_bad and not pixel_high:
                checks["openings_restored"] = "not confirmed"
            elif pixel_high:
                checks["openings_restored"] = "uncertain - pixels match your photo, Grok re-check disagrees" if not pixel_bad else "uncertain - pixels match your photo, but not clearly better than before"
            else:
                checks["openings_restored"] = "no improvement"
            if pixel_bad and all((m["after"] or 0) >= (m["before"] or 0) for m in matches):
                row.image_bytes = fixed
            issues = list(checks.get("issues") or [])
            for it in items:
                where = it.split(" at ", 1)[1].rsplit(" that ", 1)[0] if " at " in it else ""
                msg = "a window or door may have changed" + ((" (" + where + ")") if where and where != "unknown place" else "") + " - try again or use the earlier draft"
                if msg not in issues:
                    issues.append(msg)
            checks["issues"] = issues
            if not str(checks["openings_restored"]).startswith("uncertain"):
                checks["opening_warning"] = True
            else:
                row.image_bytes = fixed
                checks["issues"] = [i for i in issues if "may have changed" not in i]
            attempts = checks.setdefault("restore_attempts", [])
            attempts.append({"attempt": len(attempts) + 1, "source": "Grok box", "boxes": use,
                             "match": [m["after"] for m in matches], "outcome": checks["openings_restored"]})
            _retry_restore(row, checks, items)
            return
        attempts = checks.setdefault("restore_attempts", [])
        attempts.append({"attempt": len(attempts) + 1, "source": "Grok box", "boxes": use,
                         "match": [m["after"] for m in matches], "outcome": "restored"})
        old_issues = list(checks.get("issues") or [])
        keep = [i for i in old_issues if not (i.startswith("a window became a door") or " disappeared" in i
                                             or i.startswith("a new ") or i == "the camera angle changed")]
        new_issues = list(keep)
        for x in oc2["lost"]:
            new_issues.append(f"a {x['type']} disappeared" + (f" ({x['where']})" if x.get("where") else ""))
        for x in oc2["changed"]:
            new_issues.append(f"a {x['from']} became a {x['to']}" + (f" ({x['where']})" if x.get("where") else ""))
        for x in oc2["new"]:
            new_issues.append(f"a new {x['type']} appeared" + (f" ({x['where']})" if x.get("where") else ""))
        checks["issues_before_restore"] = old_issues
        checks["issues"] = new_issues
        checks["openings"] = oc2
        checks["openings_restored"] = f"{len(use)} restored"
        row.image_bytes = fixed
    except Exception:
        checks["openings_restored"] = "failed"

def _post(row: pm.PhotoEdit, pic: bytes, checks: dict) -> bool:
    """Finishing steps once the best draft is chosen. -> True when a landscaping second pass was started (row stays running)."""
    if row.stage == "draft" and not row.parent_id and _wants_landscape(row) and not checks.get("landscape_pass"):
        try:
            regions = checks.get("regions") or pq.find_regions(pic)
        except Exception:
            regions = None
        if regions and regions.get("beds") and pq.beds_mask((row.width, row.height), regions) is not None:
            checks["regions"] = regions
            pic = _neutral_pass(row, pic, checks)
            keep_prompt, keep_seed = row.prompt, row.seed
            row.prompt = LANDSCAPE_PASS_PROMPT
            row.seed = random.randint(1, 2_000_000_000)
            checks["landscape_pass"] = "running"          # set first: a fast reply can finish inside _submit
            row.image_bytes, row.checks = pic, dict(checks)
            try:
                _submit(row, pic)
                if row.status != "succeeded":
                    row.status = "running"
                return True
            except PhotoModeError:
                row.prompt, row.seed = keep_prompt, keep_seed
                checks["landscape_pass"] = "not started"
                row.image_bytes, row.checks = pic, dict(checks)
        else:
            checks["landscape_pass"] = "no beds found" if regions is not None else "not available"
    pic = _neutral_pass(row, pic, checks)
    row.image_bytes, row.checks = pic, dict(checks)
    return False


def _start_shrub_pass(row: pm.PhotoEdit, checks: dict) -> bool:
    """Round 6: after the landscaping pass, one extra pass only on leftover round shrubs Grok finds (about $0.02)."""
    if checks.get("shrub_pass") or checks.get("landscape_pass") not in ("done",) or not row.image_bytes:
        return False
    try:
        boxes = pq.find_round_shrubs(row.image_bytes)
    except Exception:
        boxes = None
    if not boxes:
        checks["shrub_pass"] = "none found" if boxes is not None else "not available"
        row.checks = dict(checks)
        return False
    checks["shrub_boxes"] = boxes
    checks["shrub_pass"] = "running"
    keep_prompt, keep_seed = row.prompt, row.seed
    row.prompt = SHRUB_PASS_PROMPT
    row.seed = random.randint(1, 2_000_000_000)
    row.checks = dict(checks)
    try:
        _submit(row, row.image_bytes)
        row.status = "running"
        return True
    except PhotoModeError:
        row.prompt, row.seed = keep_prompt, keep_seed
        checks["shrub_pass"] = "not started"
        row.checks = dict(checks)
        return False


def shrub_pass_2_enabled() -> bool:
    """Round 8: the second round-shrub pass is off unless PHOTO_SHRUB_PASS_2=1 (live round 7: it ran every time for
    $0.02 more and the rounded shrubs were still there)."""
    return os.environ.get("PHOTO_SHRUB_PASS_2", "").strip().lower() in ("1", "true", "yes", "on")


def _start_shrub_pass_2(row: pm.PhotoEdit, checks: dict) -> bool:
    """Round 7: if Grok still finds round shrubs after the first shrub pass, one more pass (extra cost stays about $0.04)."""
    if checks.get("shrub_pass") != "done" or checks.get("shrub_pass_2") or not row.image_bytes:
        return False
    try:
        boxes = pq.find_round_shrubs(row.image_bytes)
    except Exception:
        boxes = None
    if not boxes:
        checks["shrub_pass_2"] = "none found" if boxes is not None else "not available"
        row.checks = dict(checks)
        return False
    checks["shrub_boxes"] = boxes
    checks["shrub_pass_2"] = "running"
    keep_prompt, keep_seed = row.prompt, row.seed
    row.prompt = SHRUB_PASS_PROMPT
    row.seed = random.randint(1, 2_000_000_000)
    row.checks = dict(checks)
    try:
        _submit(row, row.image_bytes)
        row.status = "running"
        return True
    except PhotoModeError:
        row.prompt, row.seed = keep_prompt, keep_seed
        checks["shrub_pass_2"] = "not started"
        row.checks = dict(checks)
        return False


def _finish_shrubs(row: pm.PhotoEdit, res: dict) -> None:
    checks = dict(row.checks) if isinstance(row.checks, dict) else {}
    base = row.image_bytes
    try:
        out = res.get("output") or {}
        url = out.get("result") if isinstance(out, dict) else None
        if not url or not base:
            raise PhotoModeError("no picture")
        Image, _ = _pil()
        second = jpeg(Image.open(io.BytesIO(_download(url))).convert("RGB"), 93)
        cost = float(out.get("cost")) if isinstance(out.get("cost"), (int, float)) else PRICE_PER_IMAGE
        row.cost_usd = round((row.cost_usd or 0) + cost, 4)
        row.seconds = round((row.seconds or 0) + ((res.get("delayTime") or 0) + (res.get("executionTime") or 0)) / 1000.0, 1)
        mask = pq.shrub_mask((row.width, row.height), checks.get("shrub_boxes") or [])
        merged = pq.composite_beds(base, second, mask) if mask is not None else base
        if structure_score(base, merged) < STRUCTURE_OK + 0.2:
            merged = base
            if checks.get("shrub_pass_2") == "running":
                checks["shrub_pass_2"] = "rejected"
            else:
                checks["shrub_pass"] = "rejected"
        else:
            if checks.get("shrub_pass_2") == "running":
                checks["shrub_pass_2"] = "done"
            else:
                checks["shrub_pass"] = "done"
        row.image_bytes = merged
    except Exception:
        row.image_bytes = base
        if checks.get("shrub_pass_2") == "running":
            checks["shrub_pass_2"] = "failed"
        else:
            checks["shrub_pass"] = "failed"
    row.checks = checks
    if shrub_pass_2_enabled() and _start_shrub_pass_2(row, checks):
        return
    row.checks = checks
    _restore_at_end(row, checks, "finish")
    row.checks = checks
    row.status, row.error, row.finished_at = "succeeded", None, datetime.now(timezone.utc)

def _finish_landscape(row: pm.PhotoEdit, res: dict) -> None:
    """The masked second pass finished: take only its planting beds and put them into the approved draft."""
    checks = dict(row.checks) if isinstance(row.checks, dict) else {}
    base = row.image_bytes
    try:
        out = res.get("output") or {}
        url = out.get("result") if isinstance(out, dict) else None
        if not url or not base:
            raise PhotoModeError("no picture")
        Image, _ = _pil()
        second = jpeg(Image.open(io.BytesIO(_download(url))).convert("RGB"), 93)
        cost = float(out.get("cost")) if isinstance(out.get("cost"), (int, float)) else PRICE_PER_IMAGE
        row.cost_usd = round((row.cost_usd or 0) + cost, 4)
        row.seconds = round((row.seconds or 0) + ((res.get("delayTime") or 0) + (res.get("executionTime") or 0)) / 1000.0, 1)
        mask = pq.beds_mask((row.width, row.height), checks.get("regions") or {})
        merged = pq.composite_beds(base, second, mask) if mask is not None else base
        if structure_score(base, merged) < STRUCTURE_OK + 0.2:
            merged, checks["landscape_pass"] = base, "rejected (beds changed the house)"
        else:
            checks["landscape_pass"] = "done"
        row.image_bytes = merged
    except Exception:
        row.image_bytes = base
        checks["landscape_pass"] = "failed"
    row.checks = checks
    if _start_shrub_pass(row, checks):
        return
    row.checks = checks
    _restore_at_end(row, checks, "finish")
    row.checks = checks
    row.status, row.error, row.finished_at = "succeeded", None, datetime.now(timezone.utc)


def _finish(row: pm.PhotoEdit, res: dict) -> None:
    if isinstance(row.checks, dict) and (row.checks.get("shrub_pass") == "running" or row.checks.get("shrub_pass_2") == "running"):
        _finish_shrubs(row, res)
        return
    if isinstance(row.checks, dict) and row.checks.get("landscape_pass") == "running":
        _finish_landscape(row, res)
        return
    out = res.get("output") or {}
    url = out.get("result") if isinstance(out, dict) else None
    if not url:
        row.status, row.error = "failed", "The model finished without a picture"
        return
    Image, _ = _pil()
    im = Image.open(io.BytesIO(_download(url))).convert("RGB")
    if im.size != (row.width, row.height):
        im = im.resize((row.width, row.height), Image.LANCZOS)
    pic = jpeg(im, 93)
    cost = float(out.get("cost")) if isinstance(out.get("cost"), (int, float)) else PRICE_PER_IMAGE
    row.cost_usd = round((row.cost_usd or 0) + cost, 4)
    row.seconds = round((row.seconds or 0) + ((res.get("delayTime") or 0) + (res.get("executionTime") or 0)) / 1000.0, 1)
    rank, checks = evaluate(row, pic, None)
    prev = row.checks if isinstance(row.checks, dict) else {}
    for k_ in ("start_key", "rid_key"):          # round 8: keep the start keys used to spot duplicate starts
        if prev.get(k_) and isinstance(checks, dict):
            checks[k_] = prev[k_]
    if row.image_bytes and prev.get("rank") is not None and prev["rank"] > rank:
        pic, checks, rank = row.image_bytes, dict(prev), prev["rank"]       # an earlier try was better
    checks["rank"] = rank
    retry = row.stage == "draft" and not row.parent_id and (row.attempts or 1) < MAX_ATTEMPTS
    if checks.get("issues") and retry:
        # something went wrong (structure, openings or a weak paint color): keep the best so far, try again with a new seed
        row.image_bytes, row.structure_score, row.checks = pic, checks.get("structure"), checks
        row.attempts = (row.attempts or 1) + 1
        row.seed = random.randint(1, 2_000_000_000)
        if any("color" in i for i in checks["issues"]):
            row.prompt = build_prompt(row.mode, row.instructions, row.colors or [], room=row.room, keep=row.keep,
                                      strong_color=any("color" in i for i in checks["issues"]),
                                      door_retry=any("became a door" in i for i in checks["issues"]))
        _submit(row, row.input_bytes)
        return
    row.structure_score = checks.get("structure")
    row.image_bytes, row.checks = pic, dict(checks)
    if _post(row, pic, checks):
        # round 16: landscaping pass started; the opening restore runs when the later passes finish
        _debug_snapshot(row, checks, "draft-before-landscaping")
        row.checks = dict(checks)
        return
    checks = row.checks if isinstance(row.checks, dict) else checks
    _restore_at_end(row, checks, "draft")
    row.checks = checks
    row.status, row.error, row.finished_at = "succeeded", None, datetime.now(timezone.utc)


def _keep_earlier(row: pm.PhotoEdit, why: str) -> bool:
    """Round 4: a retry or the landscaping pass failed or timed out, but an earlier try already made a picture (live bungalow
    edit 8 lost its finished draft this way). Keep that picture instead of failing the edit."""
    if isinstance(row.checks, dict) and row.checks.get("shrub_pass") == "running":
        row.checks = dict(row.checks, shrub_pass="failed")
    elif isinstance(row.checks, dict) and row.checks.get("shrub_pass_2") == "running":
        row.checks = dict(row.checks, shrub_pass_2="failed")
    elif isinstance(row.checks, dict) and row.checks.get("landscape_pass") == "running":
        row.checks = dict(row.checks, landscape_pass="failed")
    elif row.image_bytes and (row.attempts or 1) > 1:
        row.checks = dict(row.checks or {}, retry_stopped=why)
    else:
        return False
    if row.stage == "draft" and not row.parent_id and row.image_bytes and isinstance(row.checks, dict):
        # round 16: the opening restore now waits until the later passes finish; do it here when they stop early
        checks = dict(row.checks)
        try:
            _restore_at_end(row, checks, "kept-earlier")
        except Exception:
            pass
        row.checks = checks
    row.status, row.error, row.finished_at = "succeeded", None, datetime.now(timezone.utc)
    return True


def refresh(row: pm.PhotoEdit) -> bool:
    if row.status in TERMINAL or not row.service_job_id:
        return False
    created = row.created_at if row.created_at.tzinfo else row.created_at.replace(tzinfo=timezone.utc)
    try:
        res = _call("GET", "status/" + row.service_job_id)
    except PhotoModeError as e:
        if (datetime.now(timezone.utc) - created).total_seconds() > TIMEOUT_S:
            if _keep_earlier(row, "status unavailable"):
                return True
            row.status, row.error = "failed", str(e)[:500]
            return True
        return False
    st = res.get("status")
    if st == "COMPLETED":
        try:
            _finish(row, res)
        except PhotoModeError as e:
            row.status, row.error = "failed", str(e)[:500]
        return True
    if st in ("FAILED", "CANCELLED", "TIMED_OUT"):
        if _keep_earlier(row, "failed"):
            return True
        row.status, row.error = "failed", (str(res.get("error") or st))[:500]
        return True
    if (datetime.now(timezone.utc) - created).total_seconds() > TIMEOUT_S:
        if _keep_earlier(row, "timeout"):
            return True
        row.status, row.error = "failed", "The model took too long (over 15 minutes) - try again"
        return True
    new = "running" if st == "IN_PROGRESS" else "queued"
    if new != row.status:
        row.status = new
        return True
    return False


def _poll(db: Session, rows: list) -> None:
    if configured() and any(refresh(r) for r in [r for r in rows if r.status not in TERMINAL]):
        db.commit()


def list_edits(db: Session, p, job_id: Optional[int] = None, limit: int = 60) -> dict:
    q = _scope(select(pm.PhotoEdit), p).options(defer(pm.PhotoEdit.image_bytes), defer(pm.PhotoEdit.input_bytes),
                                                defer(pm.PhotoEdit.original_bytes))
    if job_id:
        q = q.where(pm.PhotoEdit.job_id == int(job_id))
    rows = list(db.scalars(q.order_by(pm.PhotoEdit.id.desc()).limit(min(int(limit), 200))))
    _poll(db, rows)
    return {"configured": configured(), "edits": [serialize(r) for r in rows],
            "pending": sum(1 for r in rows if r.status not in TERMINAL)}


def get_edit(db: Session, p, edit_id: int) -> dict:
    r = _get(db, p, edit_id)
    _poll(db, [r])
    return serialize(r)


def image(db: Session, p, edit_id: int, before: bool = False, labeled: Optional[bool] = None) -> tuple[bytes, str, str]:
    r = _get(db, p, edit_id)
    if before:
        data = db.scalar(select(pm.PhotoEdit.original_bytes).where(pm.PhotoEdit.id == (r.root_id or r.id)))
        if not data:
            raise ops.NotFoundError("The original photo isn't there")
        return data, "image/jpeg", f"photo-{r.root_id or r.id}-before.jpg"
    if r.status != "succeeded":
        raise ops.ConflictError("This picture isn't finished yet")
    data = db.scalar(select(pm.PhotoEdit.image_bytes).where(pm.PhotoEdit.id == r.id))
    use_label = r.label if labeled is None else labeled
    if use_label:
        data = add_label(data, r.label_text or "Virtually staged")
    return data, "image/jpeg", f"photo-{r.id}-{r.mode}{'-full' if r.stage == 'full' else ''}.jpg"


def set_label(db: Session, p, actor: str, edit_id: int, on: bool) -> dict:
    r = _get(db, p, edit_id)
    r.label = bool(on)
    db.commit()
    return serialize(r)


def save_to_photos(db: Session, p, actor: str, edit_id: int) -> dict:
    from . import photos as photo_svc
    r = _get(db, p, edit_id)
    data, mime, _ = image(db, p, edit_id)
    cap = (f"Photo mode ({MODES.get(r.mode, {}).get('label', r.mode)}): {r.instructions}")[:200]
    ph = photo_svc.upload(db, p, actor, job_id=r.job_id, photo=(data, mime), category="before_after", caption=cap)
    r.photo_id = ph.get("id")
    db.commit()
    return {"edit": serialize(r), "photo": ph}


def discard(db: Session, p, actor: str, edit_id: int) -> dict:
    r = _get(db, p, edit_id)
    if _is_tester(p) or r.created_by_user_id == p.user_id or getattr(p, "role", "") in ("owner", "pm") or p.kind != "user":
        r.discarded = True
        ops.audit(db, p.company_id, "photo_mode.discard", "photo_edit", r.id, actor, "web", {})
        db.commit()
        return {"discarded": r.id}
    raise Forbidden("Only the person who made this picture, an owner or a project manager can remove it")
