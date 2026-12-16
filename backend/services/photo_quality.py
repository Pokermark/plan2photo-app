"""Photo mode round 2: quality helpers.
- read_features(): Grok (xAI, already paid for; XAI_API_KEY) lists the fixed features of the uploaded photo so the
  "must stay" field can be pre-filled, plus the room type, and boxes for windows / doors / openings.
- openings_check(): compares the opening boxes in the photo with the result (a window or door that disappeared, or a new
  one that appeared, e.g. the bungalow porch window that became a front door).
- color_check(): does the result show a picked siding / trim / door color?
- upscale(): Real-ESRGAN general x4v3 (BSD-3-Clause) on the app's own CPU through onnxruntime - makes the full-resolution
  copy FROM the approved draft, so it stays the same picture.
"""
from __future__ import annotations

import io
import math
import os
import threading
from pathlib import Path
from typing import Any, Optional

MODEL_DIR = Path(__file__).resolve().parent.parent / "assets"
UPSCALER_FILE = MODEL_DIR / "realesr-general-x4v3.onnx"

# ----------------------------------------------------------------------------- Grok picture reading
READ_PROMPT = (
    "You are helping a photo-editing app keep a real-estate photo's structure. Look at this photo and answer with JSON only:\n"
    '{"scene": "interior" or "exterior", "room": one of "living room","bedroom","dining room","family room","office","kitchen",'
    '"bathroom","laundry room","room" (for interiors; "" for exteriors), '
    '"fixed_features": [short names of FIXED features that must not be removed or covered: e.g. "radiator", "fireplace", '
    '"built-in shelves", "staircase", "ceiling fan", "kitchen island", "stone porch piers", "columns", "chimney", "bay window"], '
    '"openings": [{"type": "window" or "door" or "opening" (a doorway / pass-through / arch), "box": [x0, y0, x1, y1], '
    '"where": "short location"}], '
    '"furnished": true/false}\n'
    "Boxes are fractions of the image width and height (0-1). List every window and door you can see, including garage doors "
    "and glass doors; at most 30. Do not list furniture."
)


def grok_available() -> bool:
    try:
        from . import ai_assistant as ai
        return bool(ai.provider_key("grok"))
    except Exception:
        return False


def _small_jpeg(data: bytes, long_side: int = 1024) -> bytes:
    from PIL import Image
    im = Image.open(io.BytesIO(data)).convert("RGB")
    if max(im.size) > long_side:
        s = long_side / max(im.size)
        im = im.resize((round(im.width * s), round(im.height * s)), Image.LANCZOS)
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=88)
    return buf.getvalue()


def _grok(prompt: str, images: list[bytes]) -> dict:
    from . import render_reference as rr
    out, _ = rr.ask_any("grok", prompt, [(_small_jpeg(b), "image/jpeg") for b in images])
    return out


def _box(b: Any) -> Optional[list[float]]:
    try:
        x0, y0, x1, y1 = [float(v) for v in b]
    except Exception:
        return None
    if max(x0, y0, x1, y1) > 1.5:          # some models answer 0-1000 or 0-100
        d = 1000.0 if max(x0, y0, x1, y1) > 100 else 100.0
        x0, y0, x1, y1 = x0 / d, y0 / d, x1 / d, y1 / d
    x0, x1 = sorted((max(0.0, min(1.0, x0)), max(0.0, min(1.0, x1))))
    y0, y1 = sorted((max(0.0, min(1.0, y0)), max(0.0, min(1.0, y1))))
    if x1 - x0 < 0.01 or y1 - y0 < 0.01:
        return None
    return [round(x0, 4), round(y0, 4), round(x1, 4), round(y1, 4)]


def clean_reading(out: dict) -> dict:
    feats = []
    for f in out.get("fixed_features") or []:
        f = str(f).strip().lower()[:40]
        if f and f not in feats and f not in ("walls", "wall", "floor", "windows", "window", "trim"):
            feats.append(f)
    openings = []
    for o in (out.get("openings") or [])[:30]:
        if not isinstance(o, dict):
            continue
        b = _box(o.get("box"))
        t = str(o.get("type") or "opening").strip().lower()
        if b:
            openings.append({"type": t if t in ("window", "door", "opening") else "opening", "box": b,
                             "where": str(o.get("where") or "")[:60]})
    scene = "exterior" if str(out.get("scene") or "").lower().startswith("ext") else "interior"
    room = str(out.get("room") or "").strip().lower()[:40]
    return {"scene": scene, "room": room, "fixed_features": feats[:8], "openings": openings,
            "furnished": bool(out.get("furnished"))}


def read_features(photo: bytes) -> Optional[dict]:
    """-> cleaned reading, or None when Grok isn't configured or fails (Photo mode still works without it)."""
    if not grok_available():
        return None
    try:
        return clean_reading(_grok(READ_PROMPT, [photo]))
    except Exception:
        return None


RESULT_PROMPT = (
    "Image 1 is the original real-estate photo. Image 2 is an edited version of it. Answer with JSON only:\n"
    '{"openings": [{"type": "window" or "door" or "opening", "box": [x0, y0, x1, y1], "where": "short location"}], '
    '"camera_changed": true/false}\n'
    "List every window and door visible in IMAGE 2 (including garage and glass doors; at most 30). Boxes are fractions of "
    "image 2's width and height (0-1). camera_changed = true if image 2 is zoomed, cropped or taken from a different spot."
)


def read_result_openings(result: bytes, original: bytes) -> Optional[dict]:
    if not grok_available():
        return None
    try:
        out = _grok(RESULT_PROMPT, [original, result])
        c = clean_reading({"openings": out.get("openings")})
        return {"openings": c["openings"], "camera_changed": bool(out.get("camera_changed"))}
    except Exception:
        return None


# ----------------------------------------------------------------------------- openings check
def _inter(a, b) -> float:
    x0, y0 = max(a[0], b[0]), max(a[1], b[1])
    x1, y1 = min(a[2], b[2]), min(a[3], b[3])
    return max(0.0, x1 - x0) * max(0.0, y1 - y0)


def _area(b) -> float:
    return max(0.0, b[2] - b[0]) * max(0.0, b[3] - b[1])


def _edge_support(img_bytes: bytes, box) -> float:
    """Mean edge strength inside a box (used to tell a real missing opening from a missed detection)."""
    from PIL import Image, ImageFilter
    im = Image.open(io.BytesIO(img_bytes)).convert("L")
    im.thumbnail((320, 320))
    e = im.filter(ImageFilter.FIND_EDGES)
    W, H = e.size
    x0, y0, x1, y1 = int(box[0] * W) + 1, int(box[1] * H) + 1, int(box[2] * W) - 1, int(box[3] * H) - 1
    if x1 <= x0 or y1 <= y0:
        return 0.0
    crop = e.crop((x0, y0, x1, y1))
    px = list(crop.tobytes())
    return sum(px) / max(1, len(px))


def openings_check(original: bytes, result: bytes, before: list[dict], after: list[dict]) -> dict:
    """Match openings by overlap. lost = an opening in the photo with nothing overlapping it in the result AND the result is
    smooth there (edges gone). changed = same place, different kind (window -> door). new = an opening in the result that
    overlaps nothing in the photo and sits where the photo was smooth."""
    lost, changed, new = [], [], []
    used = set()
    for b in before:
        best, bi = 0.0, None
        for i, a in enumerate(after):
            ov = _inter(b["box"], a["box"]) / max(1e-6, min(_area(b["box"]), _area(a["box"])))
            if ov > best:
                best, bi = ov, i
        if best >= 0.3 and bi is not None:
            used.add(bi)
            a = after[bi]
            if a["type"] != b["type"] and "opening" not in (a["type"], b["type"]):
                changed.append({"where": b.get("where") or a.get("where"), "from": b["type"], "to": a["type"]})
        else:
            eb, ea = _edge_support(original, b["box"]), _edge_support(result, b["box"])
            if ea < 0.6 * eb:
                lost.append({"where": b.get("where"), "type": b["type"]})
    for i, a in enumerate(after):
        if i in used:
            continue
        if any(_inter(a["box"], b["box"]) / max(1e-6, min(_area(a["box"]), _area(b["box"]))) >= 0.3 for b in before):
            continue
        eb, ea = _edge_support(original, a["box"]), _edge_support(result, a["box"])
        if ea > 1.4 * max(eb, 1.0):
            new.append({"where": a.get("where"), "type": a["type"]})
    ok = not lost and not changed and not new
    return {"ok": ok, "lost": lost, "changed": changed, "new": new, "before_count": len(before), "after_count": len(after)}


# ----------------------------------------------------------------------------- color check
def _lab(rgb) -> tuple[float, float, float]:
    def f(t):
        return t / 12.92 if t <= 0.04045 else ((t + 0.055) / 1.055) ** 2.4
    r, g, b = [f(c / 255) for c in rgb]
    x = (0.4124 * r + 0.3576 * g + 0.1805 * b) / 0.95047
    y = 0.2126 * r + 0.7152 * g + 0.0722 * b
    z = (0.0193 * r + 0.1192 * g + 0.9505 * b) / 1.08883
    g2 = lambda t: t ** (1 / 3) if t > 0.008856 else 7.787 * t + 16 / 116
    fx, fy, fz = g2(x), g2(y), g2(z)
    return (116 * fy - 16, 500 * (fx - fy), 200 * (fy - fz))


def _hex(h: str) -> tuple[int, int, int]:
    h = h.lstrip("#")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))  # type: ignore[return-value]


def _chroma(l) -> float:
    return math.hypot(l[1], l[2])


def _hue_gap(a, b) -> float:
    d = abs(math.degrees(math.atan2(a[2], a[1])) - math.degrees(math.atan2(b[2], b[1]))) % 360
    return min(d, 360 - d)


def _clusters(img_bytes: bytes, k: int = 8) -> list[tuple[tuple[float, float, float], float]]:
    import random
    from PIL import Image
    im = Image.open(io.BytesIO(img_bytes)).convert("RGB")
    im.thumbnail((200, 200))
    W, H = im.size
    px = im.load()
    pts = [px[x, y] for y in range(H) for x in range(W)]
    rnd = random.Random(7)
    cent = [pts[rnd.randrange(len(pts))] for _ in range(k)]
    groups: list[list] = [[] for _ in cent]
    for _ in range(10):
        groups = [[] for _ in cent]
        for p in pts:
            j = min(range(k), key=lambda i: (p[0] - cent[i][0]) ** 2 + (p[1] - cent[i][1]) ** 2 + (p[2] - cent[i][2]) ** 2)
            groups[j].append(p)
        for i, g in enumerate(groups):
            if g:
                cent[i] = tuple(sum(c[t] for c in g) / len(g) for t in range(3))
    return [(c, len(g) / len(pts)) for c, g in zip(cent, groups) if g]


COLOR_AREAS = ("siding / body", "trim", "front door", "shutters")
COLOR_MIN_FRACTION = {"siding / body": 0.05, "trim": 0.02, "front door": 0.004, "shutters": 0.008}


def color_distance(img_bytes: bytes, area: str, hexv: str) -> Optional[float]:
    """How close the result gets to the picked color: the best-matching color cluster that covers enough of the picture.
    Chromatic targets are judged mostly by hue (sun and shade change lightness); neutral ones by full Lab distance."""
    if not hexv:
        return None
    tl = _lab(_hex(hexv))
    need = COLOR_MIN_FRACTION.get(area, 0.01)
    best = None
    for col, frac in _clusters(img_bytes):
        if frac < need:
            continue
        cl = _lab(col)
        if _chroma(tl) > 10:
            d = _hue_gap(cl, tl) + (40 if _chroma(cl) < 6 else 0) + abs(cl[0] - tl[0]) * 0.3
        else:
            d = math.dist(cl, tl)
        best = d if best is None else min(best, d)
    return round(best, 1) if best is not None else 999.0


COLOR_OK = 30.0          # calibrated Dec 16 on the round-1 exteriors: sage bungalow after 17, before 51


def color_presence(img_bytes: bytes, hexv: str) -> float:
    """Share of pixels whose color is close to the target (hue within 25 degrees for chromatic targets, Lab distance < 18
    for neutrals). Works for small surfaces such as a front door."""
    from PIL import Image
    im = Image.open(io.BytesIO(img_bytes)).convert("RGB")
    im.thumbnail((400, 400))
    tl = _lab(_hex(hexv))
    chromatic = _chroma(tl) > 10
    hit = n = 0
    px = im.load()
    W, H = im.size
    for y in range(0, H, 2):
        for x in range(0, W, 2):
            cl = _lab(px[x, y])
            n += 1
            if chromatic:
                if _chroma(cl) >= 8 and _hue_gap(cl, tl) <= 25 and abs(cl[0] - tl[0]) < 35:
                    hit += 1
            elif math.dist(cl, tl) < 18:
                hit += 1
    return round(hit / max(1, n), 4)


PRESENCE_MIN = {"siding / body": 0.04, "trim": 0.02, "front door": 0.0015, "shutters": 0.004}


def color_check(result: bytes, before: bytes, colors: list[dict]) -> list[dict]:
    out = []
    for c in colors or []:
        area = (c.get("area") or "").strip().lower()
        if area not in COLOR_AREAS or not c.get("hex"):
            continue
        d_after = color_distance(result, area, c["hex"])
        d_before = color_distance(before, area, c["hex"])
        p_after, p_before = color_presence(result, c["hex"]), color_presence(before, c["hex"])
        present = p_after >= PRESENCE_MIN.get(area, 0.01) and p_after >= 1.5 * p_before or p_before >= PRESENCE_MIN.get(area, 0.01) and p_after >= 0.8 * p_before
        close = d_after is not None and (d_after <= COLOR_OK or (d_before is not None and d_after <= 0.6 * d_before))
        ok = bool(present and (close or area in ("front door", "shutters")))
        out.append({"area": c.get("area"), "name": c.get("name"), "hex": c.get("hex"), "distance": d_after,
                    "distance_before": d_before, "presence": p_after, "presence_before": p_before, "ok": ok})
    return out


# ----------------------------------------------------------------------------- upscaler
_sess = None
_lock = threading.Lock()


def upscaler_available() -> bool:
    if not UPSCALER_FILE.exists():
        return False
    try:
        import onnxruntime  # noqa: F401
        return True
    except Exception:
        return False


def _session():
    global _sess
    with _lock:
        if _sess is None:
            import onnxruntime as ort
            so = ort.SessionOptions()
            so.intra_op_num_threads = max(1, min(4, os.cpu_count() or 1))
            _sess = ort.InferenceSession(str(UPSCALER_FILE), so, providers=["CPUExecutionProvider"])
    return _sess


def upscale(img_bytes: bytes, out_w: int, out_h: int) -> bytes:
    """Real-ESRGAN x4 of the approved draft, then Lanczos down to the target size. Same picture, sharper."""
    import numpy as np
    from PIL import Image
    im = Image.open(io.BytesIO(img_bytes)).convert("RGB")
    a = np.asarray(im).astype(np.float32) / 255.0
    H, W = a.shape[:2]
    s = _session()
    res = np.zeros((H * 4, W * 4, 3), np.float32)
    T, P = 192, 12
    for y in range(0, H, T):
        for x in range(0, W, T):
            y0, x0 = max(0, y - P), max(0, x - P)
            y1, x1 = min(H, y + T + P), min(W, x + T + P)
            o = s.run(None, {"x": a[y0:y1, x0:x1].transpose(2, 0, 1)[None]})[0][0].transpose(1, 2, 0)
            cy, cx = (y - y0) * 4, (x - x0) * 4
            hh, ww = min(T, H - y) * 4, min(T, W - x) * 4
            res[y * 4:y * 4 + hh, x * 4:x * 4 + ww] = o[cy:cy + hh, cx:cx + ww]
    up = Image.fromarray((np.clip(res, 0, 1) * 255).round().astype(np.uint8))
    if up.size != (out_w, out_h):
        up = up.resize((out_w, out_h), Image.LANCZOS)
    buf = io.BytesIO()
    up.save(buf, "JPEG", quality=93)
    return buf.getvalue()


def lanczos_upscale(img_bytes: bytes, out_w: int, out_h: int) -> bytes:
    from PIL import Image
    im = Image.open(io.BytesIO(img_bytes)).convert("RGB").resize((out_w, out_h), Image.LANCZOS)
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=93)
    return buf.getvalue()
