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


# ----------------------------------------------------------------------------- round 3: direct window/door comparison
COMPARE_PROMPT = (
    "Image 1 is the original real-estate photo. Image 2 is an edited version of the same view. Compare the WINDOWS and DOORS "
    "(including garage doors, glass/sliding doors, sidelights and dormer windows). Ignore furniture, plants and decor. Answer with JSON only:\n"
    '{"missing": [{"type": "window" or "door", "where": "short location in image 1"}], '
    '"changed": [{"where": "short location", "from": "window or door", "to": "what it became"}], '
    '"added": [{"type": "window" or "door", "where": "short location in image 2"}], '
    '"camera_changed": true/false}\n'
    "missing = an opening visible in image 1 that is gone (covered by wall, or replaced by a different feature such as a fireplace) "
    "in image 2. changed = an opening in the same place that became a different kind (e.g. a window replaced by a door, or a door "
    "replaced by a window). added = an opening in image 2 where image 1 had solid wall. Only report clear changes; empty lists if none."
)


def _items(v: Any, keys: tuple) -> list:
    out = []
    for x in (v or [])[:10] if isinstance(v, list) else []:
        if isinstance(x, dict):
            out.append({k: str(x.get(k) or "").strip().lower()[:60] for k in keys})
        elif isinstance(x, str) and x.strip():
            out.append({keys[0]: x.strip().lower()[:60]})
    return out


def compare_openings(original: bytes, result: bytes) -> Optional[dict]:
    """Round 3: Grok compares the windows and doors of the photo and the result directly. The round-2 check matched Grok's
    boxes, which were often misplaced, and missed real changes (a bungalow window turned into a door, a window turned into a
    fireplace). -> {ok, lost, changed, new, method: "compare", camera_changed} or None when Grok isn't available / fails."""
    if not grok_available():
        return None
    try:
        out = _grok(COMPARE_PROMPT, [original, result])
    except Exception:
        return None
    if not isinstance(out, dict) or not any(k in out for k in ("missing", "changed", "added")):
        return None
    lost = [{"type": x.get("type") or "window", "where": x.get("where", "")} for x in _items(out.get("missing"), ("type", "where"))]
    changed = []
    for x in _items(out.get("changed"), ("where", "from", "to")):
        fr, t = x.get("from", ""), x.get("to", "")
        f = "door" if "door" in fr else ("window" if "window" in fr else (fr or "opening"))
        t = "door" if ("door" in t and "window" not in t) else ("window" if ("window" in t and "door" not in t) else t)
        changed.append({"where": x.get("where", ""), "from": f, "to": t or "something else"})
    new = [{"type": x.get("type") or "window", "where": x.get("where", "")} for x in _items(out.get("added"), ("type", "where"))]
    return {"ok": not lost and not changed and not new, "lost": lost, "changed": changed, "new": new,
            "method": "compare", "camera_changed": bool(out.get("camera_changed"))}


CONFIRM_PROMPT = (
    "Image 1 is the original real-estate photo. Image 2 is an edited version of the same view. A first check thought these "
    "openings from image 1 are MISSING in image 2: {items}. Look again carefully at each one's place in both images. Count it "
    "as still there if an opening of the same kind is in that place in image 2, even if it is partly hidden by plants, "
    "furniture, shadow, or seen at the edge of the picture, or looks different because of new paint or trim. Answer with JSON "
    'only: {{"results": [{{"where": "as listed", "really_missing": true/false}}]}}'
)


def confirm_missing(original: bytes, result: bytes, lost: list) -> Optional[list]:
    """Round 4: re-check openings flagged as missing. -> the subset confirmed missing by this second look, or None when the
    re-check can't run (then the first check stands)."""
    if not lost or not grok_available():
        return None
    items = "; ".join(f"{x.get('type') or 'opening'} at {x.get('where') or 'unknown place'}" for x in lost)
    try:
        out = _grok(CONFIRM_PROMPT.format(items=items), [original, result])
    except Exception:
        return None
    res = out.get("results") if isinstance(out, dict) else None
    if not isinstance(res, list) or not res:
        return None
    flags = []
    for x in res:
        v = x.get("really_missing") if isinstance(x, dict) else x
        flags.append(v is True or str(v).strip().lower() in ("true", "yes"))
    if len(flags) == len(lost):
        return [x for x, f in zip(lost, flags) if f]
    # counts differ: keep an item only if some result names its place and says missing
    keep = []
    for x in lost:
        w = (x.get("where") or "").strip().lower()
        for y, f in zip(res, flags):
            yw = str(y.get("where") or "").strip().lower() if isinstance(y, dict) else ""
            if f and w and yw and (w in yw or yw in w):
                keep.append(x)
                break
    if not keep and any(flags) and len(lost) == 1:
        keep = list(lost)
    return keep


# ----------------------------------------------------------------------------- round 4: close-up re-check of "missing" openings
LOCATE_PROMPT = """Image 1 is a real-estate photo. Image 2 is an edited version of the same view. These openings from image 1 were flagged as possibly missing in image 2: {items}. For each one, give its box in image 1 as [x0, y0, x1, y1], fractions 0-1 of the width and height. Answer with JSON only: {{"results": [{{"where": "as listed", "box": [x0, y0, x1, y1]}}]}}"""

ZOOM_PROMPT = """Each image is a close-up crop of the same spot: image 1 from the original photo, image 2 from the edited version. The spot should contain this {kind} from the original. Is a {kind} or other opening (window, door, glass door, garage or porch opening) still visible at this spot in image 2? It counts as still there if it is partly hidden by plants, furniture or shadow, cut by the crop edge, or looks different because of paint, trim or lighting. Answer with JSON only: {{"still_there": true/false, "what": "short description of image 2 at this spot"}}"""


def _crop_pair(original: bytes, result: bytes, box: list, pad: float = 0.12) -> list:
    from PIL import Image
    out = []
    for data in (original, result):
        im = Image.open(io.BytesIO(data)).convert("RGB")
        W, H = im.size
        x0, y0, x1, y1 = box
        px, py = max(pad, (x1 - x0) * 0.6), max(pad, (y1 - y0) * 0.6)
        c = im.crop((int(max(0.0, x0 - px) * W), int(max(0.0, y0 - py) * H),
                     int(min(1.0, x1 + px) * W), int(min(1.0, y1 + py) * H)))
        sc = 512 / max(1, max(c.size))
        if sc > 1:
            c = c.resize((max(1, int(c.width * sc)), max(1, int(c.height * sc))))
        b = io.BytesIO()
        c.save(b, "JPEG", quality=90)
        out.append(b.getvalue())
    return out


def zoom_confirm_missing(original: bytes, result: bytes, lost: list) -> Optional[list]:
    """Round 4: re-check each opening flagged as missing on close-up crops of that spot (Grok locates the spot, then judges
    the crops). The full-image re-check kept repeating the red colonial's false 'missing door' on the shaded side opening;
    the close-up sees the opening is still there. -> subset confirmed missing, or None when the re-check can't run."""
    if not lost or not grok_available():
        return None
    items = "; ".join(f"{x.get('type') or 'opening'} at {x.get('where') or 'unknown place'}" for x in lost)
    try:
        loc = _grok(LOCATE_PROMPT.format(items=items), [original, result])
    except Exception:
        return None
    res = loc.get("results") if isinstance(loc, dict) else None
    if not isinstance(res, list) or not res:
        return None
    confirmed, judged = [], 0
    for i, x in enumerate(lost):
        w = (x.get("where") or "").strip().lower()
        cand = res[i] if i < len(res) and isinstance(res[i], dict) else None
        for y in res:
            if isinstance(y, dict) and w and w in str(y.get("where") or "").strip().lower():
                cand = y
                break
        box = _box(cand.get("box")) if isinstance(cand, dict) else None
        if not box:
            confirmed.append(x)          # can't locate it: keep the first check's finding
            continue
        try:
            z = _grok(ZOOM_PROMPT.format(kind=x.get("type") or "opening"), _crop_pair(original, result, box))
        except Exception:
            confirmed.append(x)
            continue
        st = z.get("still_there") if isinstance(z, dict) else None
        if st is None:
            confirmed.append(x)
            continue
        judged += 1
        if not (st is True or str(st).strip().lower() in ("true", "yes")):
            confirmed.append(x)
    return confirmed if judged else None


# ----------------------------------------------------------------------------- round 3: exterior regions (Grok polygons)
REGIONS_PROMPT = (
    "Find regions in this house photo. Answer with JSON only:\n"
    '{"siding": [polygon, ...], "roof": [polygon, ...], "beds": [polygon, ...], "shrubs": [polygon, ...]}\n'
    "Each polygon is a list of [x, y] points (at least 3), x and y fractions of the image width and height (0-1). "
    "siding = the exterior wall surfaces of the house (siding, brick, stucco), not the roof, windows, doors, trim, porch floor "
    "or foundation. roof = the roof surfaces. beds = the planting beds and landscaped borders around the house and yard "
    "(mulch, shrubs, flowers, ornamental grasses), not the lawn, driveway, walkway or steps. shrubs = shrubs and bushes growing right against the house foundation or porch (foundation plantings), including trimmed round ones, even when they are not in a mulched bed. Use up to 12 polygons per list; "
    "empty list if none."
)


def _poly(p: Any) -> Optional[list]:
    if not isinstance(p, list):
        return None
    pts = []
    for q in p[:60]:
        try:
            x, y = float(q[0]), float(q[1])
        except Exception:
            continue
        if max(abs(x), abs(y)) > 1.5:
            d = 1000.0 if max(abs(x), abs(y)) > 100 else 100.0
            x, y = x / d, y / d
        pts.append([max(0.0, min(1.0, x)), max(0.0, min(1.0, y))])
    return pts if len(pts) >= 3 else None


def clean_regions(out: Any) -> dict:
    res = {}
    for k in ("siding", "roof", "beds", "shrubs"):
        v = out.get(k) if isinstance(out, dict) else None
        res[k] = [q for q in (_poly(p) for p in (v or [])[:12]) if q] if isinstance(v, list) else []
    return res


def find_regions(img: bytes) -> Optional[dict]:
    """Grok (xAI API, already used by the app) outlines siding, roof and planting beds as polygons. None if unavailable."""
    if not grok_available():
        return None
    try:
        return clean_regions(_grok(REGIONS_PROMPT, [img]))
    except Exception:
        return None


def poly_mask(size: tuple, polys: list) -> Any:
    from PIL import Image, ImageDraw
    m = Image.new("L", size, 0)
    d = ImageDraw.Draw(m)
    for p in polys or []:
        if len(p) >= 3:
            d.polygon([(x * size[0], y * size[1]) for x, y in p], fill=255)
    return m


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


# ----------------------------------------------------------------------------- round 3: near-neutral paint (LAB on the siding mask)
def lab_to_rgb(L: float, a: float, b: float) -> tuple:
    fy = (L + 16) / 116
    fx, fz = fy + a / 500, fy - b / 200

    def fi(t):
        return t ** 3 if t ** 3 > 0.008856 else (t - 16 / 116) / 7.787
    x, y, z = 0.95047 * fi(fx), fi(fy), 1.08883 * fi(fz)
    r = 3.2406 * x - 1.5372 * y - 0.4986 * z
    g = -0.9689 * x + 1.8758 * y + 0.0415 * z
    bb = 0.0557 * x - 0.2040 * y + 1.0570 * z

    def enc(c):
        c = max(0.0, min(1.0, c))
        return int(round(255 * (12.92 * c if c <= 0.0031308 else 1.055 * c ** (1 / 2.4) - 0.055)))
    return (enc(r), enc(g), enc(bb))


def _median(v: list) -> float:
    v = sorted(v)
    n = len(v)
    return v[n // 2] if n % 2 else (v[n // 2 - 1] + v[n // 2]) / 2


NEUTRAL_CHROMA = 12.0     # picked colors with less chroma than this (greige, light gray, off-white, beige) get the LAB pass
NEUTRAL_DE_OK = 6.0       # siding median within this Lab distance of the swatch = clearly that color


def is_neutral(hexv: str) -> bool:
    try:
        return _chroma(_lab(_hex(hexv))) < NEUTRAL_CHROMA
    except Exception:
        return False


def siding_mask(im: Any, regions: dict, ctol: float = 11.0, lwin: float = 24.0) -> tuple:
    """Siding pixels: inside Grok's siding polygons (minus the roof), close in chroma to the dominant siding color and within
    a lightness window (drops windows, trim, shutters, shadows). -> (mask L image, median Lab of the mask) or (None, None)."""
    from PIL import Image, ImageFilter, ImageChops
    W, H = im.size
    pm = poly_mask((W, H), regions.get("siding") or [])
    if regions.get("roof"):
        pm = ImageChops.subtract(pm, poly_mask((W, H), regions["roof"]).filter(ImageFilter.MaxFilter(3)))
    px, mp = im.load(), pm.load()
    pts = [_lab(px[x, y]) for y in range(0, H, 2) for x in range(0, W, 2) if mp[x, y]]
    if len(pts) < 50:
        return None, None
    sa, sb = _median([p[1] for p in pts]), _median([p[2] for p in pts])
    close = [p for p in pts if math.hypot(p[1] - sa, p[2] - sb) < ctol]
    sl = _median([p[0] for p in (close or pts)])
    m = Image.new("L", (W, H), 0)
    out = m.load()
    for y in range(H):
        for x in range(W):
            if not mp[x, y]:
                continue
            L, a, b = _lab(px[x, y])
            if math.hypot(a - sa, b - sb) < ctol and abs(L - sl) < lwin and L > 20:
                out[x, y] = 255
    m = m.filter(ImageFilter.MedianFilter(5)).filter(ImageFilter.ModeFilter(5))
    # round 4: close gaps (between boards, blotchy model paint) inside Grok's siding polygons so the shift is even;
    # a patchy mask lightened only part of the siding and left blotches (live red colonial, light gray)
    k = max(3, int(W * 0.03)) | 1
    m = m.point(lambda v: 255 if v > 128 else 0).filter(ImageFilter.MaxFilter(k)).filter(ImageFilter.MinFilter(k))
    m = ImageChops.multiply(m, pm.point(lambda v: 255 if v > 128 else 0))
    px2, o = px, m.load()
    for y in range(H):
        for x in range(W):
            if o[x, y] and _lab(px2[x, y])[0] < 22:      # dark window glass / deep shadow
                o[x, y] = 0
    m = m.filter(ImageFilter.MedianFilter(5))
    sel = _mask_median_lab(im, m)
    if sel is None:
        return None, None
    return m.filter(ImageFilter.GaussianBlur(0.8)), sel


def _mask_median_lab(im: Any, m: Any) -> Optional[tuple]:
    px, mp = im.load(), m.load()
    W, H = im.size
    sel = [_lab(px[x, y]) for y in range(0, H, 2) for x in range(0, W, 2) if mp[x, y] > 200]
    if len(sel) < 30:
        return None
    return tuple(_median([l[i] for l in sel]) for i in range(3))


def lab_transfer(im: Any, mask: Any, med: tuple, target_hex: str, light_cap: float = 30.0) -> tuple:
    """Shift the masked pixels in Lab so their median lands on the picked swatch (lightness shift capped so sun/shade and
    lap-siding texture stay)."""
    t = _lab(_hex(target_hex))
    dL = max(-light_cap, min(light_cap, t[0] - med[0]))
    da, db = t[1] - med[1], t[2] - med[2]
    out = im.copy()
    px, mp, op = im.load(), mask.load(), out.load()
    W, H = im.size
    for y in range(H):
        for x in range(W):
            w = mp[x, y] / 255.0
            if w <= 0.02:
                continue
            L, a, b = _lab(px[x, y])
            op[x, y] = lab_to_rgb(L + dL * w, a + da * w, b + db * w)
    return out, (round(dL, 1), round(da, 1), round(db, 1))


def neutral_paint_pass(pic: bytes, colors: list, regions: Optional[dict]) -> tuple:
    """Round 3: for a near-neutral siding color, measure the siding in Lab against the picked swatch and, when it is off by
    more than NEUTRAL_DE_OK, move the siding mask to the swatch. -> (new jpeg or None, info dict)."""
    import io
    from PIL import Image
    tgt = None
    for c in colors or []:
        area = (c.get("area") or "").strip().lower()
        if area in ("siding / body", "siding", "body") and c.get("hex") and is_neutral(c["hex"]):
            tgt = c
            break
    if not tgt:
        return None, None
    info: dict = {"area": tgt.get("area"), "name": tgt.get("name"), "hex": tgt["hex"], "applied": False}
    if not regions or not regions.get("siding"):
        info["note"] = "siding not found"
        return None, info
    im = Image.open(io.BytesIO(pic)).convert("RGB")
    m, med = siding_mask(im, regions)
    if m is None:
        # round 5: fall back to Grok siding polygons minus roof and dark glass, instead of skipping the paint pass
        # - live Craftsman edit 12 was skipped with "siding mask too small"
        from PIL import ImageChops, ImageFilter
        pm = poly_mask(im.size, regions.get("siding") or [])
        if regions.get("roof"):
            pm = ImageChops.subtract(pm, poly_mask(im.size, regions["roof"]).filter(ImageFilter.MaxFilter(3)))
        pxd, pmd = im.load(), pm.load()
        for y in range(im.size[1]):
            for x in range(im.size[0]):
                if pmd[x, y] and _lab(pxd[x, y])[0] < 22:
                    pmd[x, y] = 0
        med = _mask_median_lab(im, pm)
        if med is None:
            info["note"] = "siding mask too small"
            return None, info
        m = pm.filter(ImageFilter.GaussianBlur(0.8))
        info["mask"] = "siding polygons - fallback"
    t = _lab(_hex(tgt["hex"]))
    de = math.dist(med, t)
    info.update({"siding_lab": [round(v, 1) for v in med], "swatch_lab": [round(v, 1) for v in t], "de_before": round(de, 1)})
    if de <= NEUTRAL_DE_OK:
        return None, info
    # round 5: a dark or shaded siding going to off-white needs more than a 30 L lift (live Craftsman edit 13 stopped at
    # de 21.4). Allow up to 50 when the swatch is light; texture is kept because every pixel moves by the same amount.
    cap = 50.0 if t[0] >= 85 else 30.0
    out, shift = lab_transfer(im, m, med, tgt["hex"], light_cap=cap)
    med2 = _mask_median_lab(out, m)
    info.update({"applied": True, "shift": list(shift), "de_after": round(math.dist(med2, t), 1) if med2 else None})
    buf = io.BytesIO()
    out.save(buf, "JPEG", quality=93)
    return buf.getvalue(), info


# ----------------------------------------------------------------------------- round 3: masked landscaping pass
def _odd(n: int) -> int:
    n = max(3, int(n))
    return n if n % 2 else n + 1


def beds_mask(size: tuple, regions: dict, grow_up: float = 0.12) -> Optional[Any]:
    """Planting-bed mask from Grok's bed polygons plus shrubs at the foundation, dilated (round 4: wider, so leftover round
    shrubs at the edges are covered), grown upward (plants stand above the bed line), minus the siding, soft edge.
    None when no beds or shrubs were found."""
    from PIL import Image, ImageChops, ImageFilter
    W, H = size
    if not regions or not (regions.get("beds") or regions.get("shrubs")):
        return None
    m = poly_mask((W, H), list(regions.get("beds") or []) + list(regions.get("shrubs") or []))
    grown = m.filter(ImageFilter.MaxFilter(_odd(W * 0.025)))
    up = int(H * grow_up)
    step = max(2, up // 12)
    for sh in range(step, up + 1, step):
        t = Image.new("L", (W, H), 0)
        t.paste(m.crop((0, sh, W, H)), (0, 0))
        grown = ImageChops.lighter(grown, t)
    grown = grown.filter(ImageFilter.MaxFilter(_odd(W * 0.012)))
    if regions.get("siding"):
        grown = ImageChops.subtract(grown, poly_mask((W, H), regions["siding"]))
    if grown.getbbox() is None:
        return None
    return grown.filter(ImageFilter.GaussianBlur(5))


def composite_beds(base: bytes, second: bytes, mask: Any) -> bytes:
    """Keep the approved draft everywhere except the planting beds, which come from the second (landscaping) pass."""
    import io
    from PIL import Image
    a = Image.open(io.BytesIO(base)).convert("RGB")
    b = Image.open(io.BytesIO(second)).convert("RGB")
    if b.size != a.size:
        b = b.resize(a.size, Image.LANCZOS)
    out = Image.composite(b, a, mask if mask.size == a.size else mask.resize(a.size))
    buf = io.BytesIO()
    out.save(buf, "JPEG", quality=93)
    return buf.getvalue()


# ----------------------------------------------------------------------------- round 6: restore openings from the source photo
LOCATE_CHANGED_PROMPT = """Image 1 is the original real-estate photo. Image 2 is an edited version of the same view. In image 2 these openings differ from image 1: {items}. For each one give: box_before = the ORIGINAL opening in image 1 including its frame, trim and sill, down to its bottom edge; box_after = the same spot in image 2 covering everything that replaced it, down to its bottom edge (a door down to the threshold, plus any new sidelights). Boxes are [x0, y0, x1, y1] fractions 0-1. Answer with JSON only: {{"results": [{{"where": "as listed", "box_before": [x0, y0, x1, y1], "box_after": [x0, y0, x1, y1]}}]}}"""


def _median_lab(vals: list) -> list:
    import statistics
    return [statistics.median(v[k] for v in vals) for k in range(3)]


def restore_openings(original: bytes, result: bytes, boxes: list) -> bytes:
    """Paste the original photo back inside each box (union of the opening before and after), feathered, with the pasted
    wall/trim pixels just inside the edge shifted toward the result so the seam matches the new paint. boxes: fractions."""
    import io, statistics
    from PIL import Image, ImageDraw, ImageFilter
    A = Image.open(io.BytesIO(original)).convert("RGB")
    B = Image.open(io.BytesIO(result)).convert("RGB")
    if A.size != B.size:
        A = A.resize(B.size, Image.LANCZOS)
    W, H = B.size
    out = B.copy()
    for bx in boxes:
        pad = 0.012
        x0, y0 = max(0.0, bx[0] - pad), max(0.0, bx[1] - pad)
        x1, y1 = min(1.0, bx[2] + pad), min(1.0, bx[3] + pad)
        box = (int(x0 * W), int(y0 * H), int(x1 * W), int(y1 * H))
        if box[2] - box[0] < 6 or box[3] - box[1] < 6:
            continue
        g = max(6, int(W * 0.01))
        ring = Image.new("L", (W, H), 0)
        d = ImageDraw.Draw(ring)
        d.rectangle((box[0] - g, box[1] - g, box[2] + g, box[3] + g), fill=255)
        d.rectangle(box, fill=0)
        rp = ring.load()
        xs = range(max(0, box[0] - g), min(W, box[2] + g))
        ys = range(max(0, box[1] - g), min(H, box[3] + g))
        sa = [pq_lab for pq_lab in (_lab(A.getpixel((x, y))) for y in ys for x in xs if rp[x, y])]
        sb = [_lab(B.getpixel((x, y))) for y in ys for x in xs if rp[x, y]]
        Ap = A.copy()
        if len(sa) >= 20:
            def light_med(vals):
                cut = sorted(v[0] for v in vals)[len(vals) // 2]
                return _median_lab([v for v in vals if v[0] >= cut] or vals)
            wa, wb = light_med(sa), light_med(sb)
            shift = [wb[k] - wa[k] for k in range(3)]
            band = max(4, int(min(box[2] - box[0], box[3] - box[1]) * 0.12))   # only near the edge
            pp = Ap.load()
            for y in range(box[1], box[3]):
                for x in range(box[0], box[2]):
                    edge = min(x - box[0], box[2] - 1 - x, y - box[1], box[3] - 1 - y)
                    if edge >= band:
                        continue
                    L, a, b = _lab(pp[x, y])
                    dist = ((L - wa[0]) ** 2 + (a - wa[1]) ** 2 + (b - wa[2]) ** 2) ** 0.5
                    w = max(0.0, min(1.0, (22 - dist) / 8)) * (1 - edge / band)
                    if w > 0:
                        pp[x, y] = lab_to_rgb(L + shift[0] * w, a + shift[1] * w, b + shift[2] * w)
        m = Image.new("L", (W, H), 0)
        ImageDraw.Draw(m).rectangle(box, fill=255)
        out.paste(Ap, (0, 0), m.filter(ImageFilter.GaussianBlur(max(3, int(W * 0.006)))))   # round 8: wider feather
        try:
            recolor_restored_patch(original, b"", box, out)
        except Exception:
            pass
        try:
            blend_restored_seam(box, out, B)
        except Exception:
            pass
    buf = io.BytesIO()
    out.save(buf, "JPEG", quality=93)
    return buf.getvalue()


def blend_restored_seam(box: tuple, out: Any, result: Any) -> None:
    """Round 8: hide the faint rectangle around a restored opening.
    lighting/colour: a smooth field of the difference between the picture just outside the patch edge and just inside it
    (only wall-like pixels count) is spread inward, fading to zero toward the patch edge... see code: the correction is full
    just inside the edge and fades out toward the opening, so the patch edge meets its surroundings.
    noise: the source photo is often softer than the edit; add the edit's fine grain (result minus its blur) inside the patch.
    In place on out."""
    import statistics
    from PIL import Image, ImageFilter
    W, H = out.size
    x0, y0, x1, y1 = box
    bw, bh = x1 - x0, y1 - y0
    if bw < 12 or bh < 12:
        return
    sm = out.filter(ImageFilter.GaussianBlur(max(2.0, W * 0.004)))
    sp = sm.load()
    rf = result.filter(ImageFilter.GaussianBlur(1.0)).load()
    rp = result.load()
    op = out.load()
    gap = max(2, int(W * 0.004))
    strip = max(3, int(W * 0.006))

    def wallish(v):
        return v[0] > 35 and abs(v[1]) < 22 and abs(v[2]) < 30

    def diff(inside, outside):
        ins = [_lab(sp[x, y]) for x, y in inside if 0 <= x < W and 0 <= y < H]
        outs = [_lab(sp[x, y]) for x, y in outside if 0 <= x < W and 0 <= y < H]
        ins = [v for v in ins if wallish(v)]
        outs = [v for v in outs if wallish(v)]
        if len(ins) < 3 or len(outs) < 3:
            return None
        mi = [statistics.median(v[k] for v in ins) for k in range(3)]
        mo = [statistics.median(v[k] for v in outs) for k in range(3)]
        return [max(-16.0, min(16.0, mo[k] - mi[k])) for k in range(3)]

    win = max(4, int(min(bw, bh) * 0.08))
    prof = {"left": [], "right": [], "top": [], "bottom": []}
    for y in range(y0, y1):
        ya, yb = max(y0, y - win), min(y1, y + win + 1)
        prof["left"].append(diff([(x0 + gap + k, yy) for k in range(strip) for yy in range(ya, yb)],
                                 [(x0 - 1 - gap - k, yy) for k in range(strip) for yy in range(ya, yb)]))
        prof["right"].append(diff([(x1 - 1 - gap - k, yy) for k in range(strip) for yy in range(ya, yb)],
                                  [(x1 + gap + k, yy) for k in range(strip) for yy in range(ya, yb)]))
    for x in range(x0, x1):
        xa, xb = max(x0, x - win), min(x1, x + win + 1)
        prof["top"].append(diff([(xx, y0 + gap + k) for k in range(strip) for xx in range(xa, xb)],
                                [(xx, y0 - 1 - gap - k) for k in range(strip) for xx in range(xa, xb)]))
        prof["bottom"].append(diff([(xx, y1 - 1 - gap - k) for k in range(strip) for xx in range(xa, xb)],
                                   [(xx, y1 + gap + k) for k in range(strip) for xx in range(xa, xb)]))

    def fill(lst):
        known = [i for i, v in enumerate(lst) if v is not None]
        if not known:
            return [[0.0, 0.0, 0.0]] * len(lst)
        res = []
        for i in range(len(lst)):
            j = min(known, key=lambda k: abs(k - i))
            res.append(lst[j])
        # smooth along the edge
        r = max(2, win)
        return [[statistics.mean(res[k][c] for k in range(max(0, i - r), min(len(res), i + r + 1))) for c in range(3)]
                for i in range(len(res))]

    prof = {k: fill(v) for k, v in prof.items()}
    reach_x = max(6, int(bw * 0.35))
    reach_y = max(6, int(bh * 0.35))
    for y in range(max(0, y0), min(H, y1)):
        for x in range(max(0, x0), min(W, x1)):
            dl, dr, dt, db_ = x - x0, x1 - 1 - x, y - y0, y1 - 1 - y
            cur = op[x, y]
            v = _lab(cur)
            if wallish(_lab(sp[x, y])):
                acc = [0.0, 0.0, 0.0]
                wsum = 0.0
                for name, d, reach, idx in (("left", dl, reach_x, y - y0), ("right", dr, reach_x, y - y0),
                                           ("top", dt, reach_y, x - x0), ("bottom", db_, reach_y, x - x0)):
                    if d >= reach:
                        continue
                    w = (1.0 - d / reach) ** 1.5
                    p = prof[name][idx]
                    for k in range(3):
                        acc[k] += p[k] * w
                    wsum += w
                if wsum > 0:
                    cur = lab_to_rgb(*[v[k] + acc[k] / wsum for k in range(3)])
                    v = _lab(cur)
            if v[0] > 25:
                dmin = min(dl, dr, dt, db_)
                g = 0.7 * min(1.0, dmin / max(2, gap * 2))
                cur = tuple(max(0, min(255, int(round(cur[k] + g * (rp[x, y][k] - rf[x, y][k]))))) for k in range(3))
            op[x, y] = cur


def recolor_restored_patch(original: bytes, restored: bytes, box: tuple, out: Any) -> int:
    """Round 7: inside a restored-opening patch, move old wall/siding and trim colors to the new paint around the patch
    (LAB shift), keeping the window glass and its frame from the source. Works in place on out (PIL RGB). -> pixels changed."""
    import statistics
    from PIL import Image, ImageFilter
    A = Image.open(io.BytesIO(original)).convert("RGB")
    if A.size != out.size:
        A = A.resize(out.size, Image.LANCZOS)
    W, H = out.size
    # new paint: median of the result pixels in a ring around the patch (skip very dark)
    g = max(8, int(W * 0.06))
    ring = []
    op = out.load()
    for y in range(max(0, box[1] - g), min(H, box[3] + g)):
        for x in range(max(0, box[0] - g), min(W, box[2] + g)):
            if box[0] <= x < box[2] and box[1] <= y < box[3]:
                continue
            v = _lab(op[x, y])
            if v[0] > 30:
                ring.append(v)
    if len(ring) < 30:
        return 0
    tgt = [statistics.median(p[k] for p in ring) for k in range(3)]
    # glass + frame kept from the source: bluish glass, grown a little to cover the frame
    gm = Image.new("L", A.size, 0)
    gp, ap, lp = gm.load(), A.load(), A.convert("L").load()
    for y in range(max(0, box[1] - g), min(H, box[3] + g)):
        for x in range(max(0, box[0] - g), min(W, box[2] + g)):
            r_, g_, b_ = ap[x, y]
            if b_ > r_ + 12 and lp[x, y] < 170:
                gp[x, y] = 255
    gm = gm.filter(ImageFilter.MedianFilter(5))
    keep = gm.filter(ImageFilter.MaxFilter(int(W * 0.009) | 1))
    kp = keep.load()
    vals = {}
    for y in range(box[1], box[3]):
        for x in range(box[0], box[2]):
            if kp[x, y] <= 100:
                vals[(x, y)] = _lab(op[x, y])
    warm = [v for v in vals.values() if v[2] > 14 and v[0] > 35 and v[1] < 18]
    if len(warm) < 40:
        return 0                      # nothing of the old warm wall color in the patch
    src = [statistics.median(p[k] for p in warm) for k in range(3)]
    if src[2] - tgt[2] < 6 and abs(src[1] - tgt[1]) < 6:
        return 0                      # patch already matches the new paint
    shift = [tgt[k] - src[k] for k in range(3)]
    n = 0
    for (x, y), v in vals.items():
        L_, a_, b_ = v
        w = max(0.0, min(1.0, (b_ - (tgt[2] + 4)) / max(3.0, (src[2] + tgt[2]) / 2 - tgt[2] - 4)))
        if a_ > 25:
            w = 0.0                   # saturated red objects (chairs, flowers)
        if 18 < L_ < 62 and 8 < a_ <= 25:
            w = 1.0                   # darker reddish-brown trim
        if L_ < 18:
            w = 0.0
        if w > 0:
            n += 1
            op[x, y] = lab_to_rgb(L_ + shift[0] * w, a_ + shift[1] * w, b_ + shift[2] * w)
    return n


def locate_changed(original: bytes, result: bytes, items: list) -> Optional[list]:
    """Grok boxes for openings that changed or went missing. items: text descriptions. -> list of union boxes (fractions),
    aligned with items, None entries when not located; None when Grok fails."""
    if not items or not grok_available():
        return None
    desc = "; ".join(items)
    try:
        out = _grok(LOCATE_CHANGED_PROMPT.format(items=desc), [original, result])
    except Exception:
        return None
    res = out.get("results") if isinstance(out, dict) else None
    if not isinstance(res, list) or not res:
        return None
    boxes = []
    for i in range(len(items)):
        r = res[i] if i < len(res) and isinstance(res[i], dict) else None
        bb = _box(r.get("box_before")) if r else None
        ba = _box(r.get("box_after")) if r else None
        if bb and ba and (min(bb[2], ba[2]) - max(bb[0], ba[0]) < 0 or min(bb[3], ba[3]) - max(bb[1], ba[1]) < 0):
            bb = None if ba else bb          # boxes that do not overlap: trust the after box
        parts = [b for b in (bb, ba) if b]
        if not parts:
            boxes.append(None)
            continue
        u = [min(b[0] for b in parts), min(b[1] for b in parts), max(b[2] for b in parts), max(b[3] for b in parts)]
        if (u[2] - u[0]) * (u[3] - u[1]) > 0.35:      # implausibly large for one opening
            boxes.append(None)
            continue
        boxes.append(u)
    return boxes

# ----------------------------------------------------------------------------- round 6: leftover round shrubs
ROUND_SHRUB_PROMPT = """Look at this house photo. Find ROUND trimmed shrubs: bushes clipped into balls or rounded mounds (for example round boxwood, round burgundy loropetalum balls, trimmed round shrubs), in the planting beds, along the walkway or path, or at the foundation. Include large rounded mounds in the foreground. Do not include ornamental grasses, palm-like plants, trees or flowers. Answer with JSON only: {{"round_shrubs": [{{"box": [x0, y0, x1, y1], "where": "short location"}}]}} where boxes are fractions 0-1 of width and height."""


def find_round_shrubs(pic: bytes) -> Optional[list]:
    if not grok_available():
        return None
    try:
        out = _grok(ROUND_SHRUB_PROMPT, [pic])
    except Exception:
        return None
    v = out.get("round_shrubs") if isinstance(out, dict) else None
    if not isinstance(v, list):
        return None
    boxes = []
    for s in v[:10]:
        b = _box(s.get("box")) if isinstance(s, dict) else None
        if b and (b[2] - b[0]) * (b[3] - b[1]) < 0.12 and b[1] > 0.3:
            boxes.append(b)
    return boxes


def shrub_mask(size: tuple, boxes: list) -> Optional[Any]:
    """Soft mask over the round-shrub boxes, grown a little."""
    from PIL import Image, ImageDraw, ImageFilter
    if not boxes:
        return None
    W, H = size
    m = Image.new("L", (W, H), 0)
    d = ImageDraw.Draw(m)
    for b in boxes:
        px, py = (b[2] - b[0]) * 0.22, (b[3] - b[1]) * 0.22   # round 7: slightly larger margin
        x0, y0, x1, y1 = max(0.0, b[0] - px), max(0.0, b[1] - py), min(1.0, b[2] + px), min(1.0, b[3] + py)
        d.ellipse((x0 * W, y0 * H, x1 * W, y1 * H), fill=255)
    return m.filter(ImageFilter.GaussianBlur(max(3, W // 250)))

# ----------------------------------------------------------------------------- round 9: pixel check that a restored opening really matches the photo

def grid_lines(img: bytes, box: list, thr: int = 25) -> Optional[tuple]:
    """Round 12: count the window grid bars inside box: columns where a vertical edge runs down most of the box, and rows\n    where a horizontal edge runs across most of it. -> (vertical bars, horizontal bars) or None."""
    try:
        from PIL import Image
        S = (640, 424)
        W, H = S
        L = list(Image.open(io.BytesIO(img)).convert("L").resize(S).getdata())
        x0, y0 = max(1, int(box[0] * W)), max(1, int(box[1] * H))
        x1, y1 = min(W - 1, int(box[2] * W)), min(H - 1, int(box[3] * H))
        w, h = x1 - x0, y1 - y0
        if w < 8 or h < 8:
            return None
        vc = sum(1 for x in range(x0, x1)
                 if sum(1 for y in range(y0, y1) if abs(L[y * W + x + 1] - L[y * W + x - 1]) > thr) > 0.45 * h)
        hc = sum(1 for y in range(y0, y1)
                 if sum(1 for x in range(x0, x1) if abs(L[(y + 1) * W + x] - L[(y - 1) * W + x]) > thr) > 0.45 * w)
        return vc, hc
    except Exception:
        return None


def inner_box(box: list) -> list:
    """the middle of an opening (glass and bars), without the surrounding trim and wall"""
    w, h = box[2] - box[0], box[3] - box[1]
    return [box[0] + 0.15 * w, box[1] + 0.17 * h, box[2] - 0.16 * w, box[3] - 0.16 * h]


def grid_kept(original: bytes, result: bytes, box: list) -> bool:
    """Round 12: True when the result still shows the original opening's window grid inside the opening located in the\n    photo, even if it is a little larger or shifted (so the edge match is low). Edit 36's restored window scored 0.148 on\n    edges but kept its horizontal bars (24 vs 17 in the photo); the doors of edits 29 and 31 kept 9 and 2."""
    loc = locate_original_opening(original, box) or box
    ib = inner_box(loc)
    go, gr = grid_lines(original, ib), grid_lines(result, ib)
    if not go or not gr or go[1] < 8:
        return False
    return gr[1] >= 0.75 * go[1] and gr[0] >= 0.5 * go[0]


def opening_ok_final(original: bytes, result: bytes, box: list) -> tuple:
    """Round 12 final check: the edge match, or the window grid kept. -> (ok, edge score, grid kept)"""
    m = opening_match(original, result, box)
    if m is None:
        return True, m, False
    loc = locate_original_opening(original, box) or box
    ib = inner_box(loc)
    go = grid_lines(original, ib)
    if not go or go[1] < 8:
        return m >= OPENING_MATCH_MIN, m, False   # the photo's opening has no grid to check: edge match only
    # round 13: the window grid must be kept. Doors that replaced the porch window score 0.239-0.254 on edges inside the
    # opening located in the photo (above 0.18), but keep only 9 and 2 of the photo's horizontal bars.
    g = grid_kept(original, result, box)
    if not g or door_shaped(original, result, box):
        return False, m, g
    return (m >= OPENING_MATCH_MIN or g), m, g




def door_shaped(original: bytes, result: bytes, box: list) -> bool:
    """Round 13: a door reaches down to the porch floor where the photo's window has its sill and the wall below. Look at
    the band from just above the photo window's sill to just below it, inside the opening located in the photo: the window
    keeps its sill lines (8-10 horizontal bars), the doors of edits 29 and 31 keep 3 and 0. The opening is also door-shaped
    if that band is much taller relative to its width than in the photo. -> True when the result looks like a door."""
    loc = locate_original_opening(original, box) or box
    h = loc[3] - loc[1]
    band = [loc[0] + 0.19 * (loc[2] - loc[0]), loc[1] + 0.62 * h, loc[2] - 0.19 * (loc[2] - loc[0]), min(1.0, loc[3] - 0.10 * h)]
    go, gr = grid_lines(original, band), grid_lines(result, band)
    if not go or not gr or go[1] < 5:
        return False
    return gr[1] < 0.5 * go[1]

def locate_original_opening(original: bytes, grok_box: list) -> Optional[list]:
    """Round 10: find the opening in the ORIGINAL photo near Grok's box. A window or door is a darker rectangle inside a
    lighter frame/wall, so search rectangles near Grok's box (0.7-1.3x its size, within 9% of the picture) and pick the one
    whose inside is darkest compared with the ring just outside it, with a small penalty for moving away from Grok's box.
    On the bungalow photo this finds the porch window (about [0.41, 0.42, 0.59, 0.63]) from boxes shifted up, down or sideways.
    Returns fractions, or None."""
    try:
        from PIL import Image
        S = (640, 424)
        W, H = S
        G = list(Image.open(io.BytesIO(original)).convert("L").resize(S).getdata())
        I = [[0] * (W + 1) for _ in range(H + 1)]
        for y in range(H):
            rs = 0
            for x in range(W):
                rs += G[y * W + x]
                I[y + 1][x + 1] = I[y][x + 1] + rs

        def mean(l, t, r, b):
            return (I[b][r] - I[t][r] - I[b][l] + I[t][l]) / max(1, (b - t) * (r - l))

        gx0, gy0, gx1, gy1 = grok_box[:4]
        gw, gh = (gx1 - gx0) * W, (gy1 - gy0) * H
        if gw < 8 or gh < 8:
            return None
        best = None
        for fw in (0.7, 0.85, 1.0, 1.15, 1.3):
            w = int(gw * fw)
            for fh in (0.7, 0.85, 1.0, 1.15, 1.3):
                h = int(gh * fh)
                for t in range(max(3, int((gy0 - 0.09) * H)), int((gy0 + 0.09) * H) + 1, 3):
                    b = t + h
                    if b > H - 3:
                        continue
                    for l in range(max(3, int((gx0 - 0.09) * W)), int((gx0 + 0.09) * W) + 1, 3):
                        r = l + w
                        if r > W - 3:
                            continue
                        inside = mean(l, t, r, b)
                        ring = (mean(l - 3, t - 3, r + 3, t) + mean(l - 3, b, r + 3, b + 3)
                                + mean(l - 3, t, l, b) + mean(r, t, r + 3, b)) / 4
                        dist = abs((l + r) / 2 / W - (gx0 + gx1) / 2) + abs((t + b) / 2 / H - (gy0 + gy1) / 2)
                        sc = ring - inside - 80 * dist
                        if best is None or sc > best[0]:
                            best = (sc, [l / W, t / H, r / W, b / H])
        if best is None or best[0] < 15:
            return None
        l, t, r, b = best[1]
        # include the trim/sill around the dark glass
        return [round(max(0.0, l - 0.012), 4), round(max(0.0, t - 0.012), 4),
                round(min(1.0, r + 0.012), 4), round(min(1.0, b + 0.03), 4)]
    except Exception:
        return None


def candidate_boxes(grok_box: list, original: Optional[bytes] = None) -> list:
    """Round 10: boxes to try when the Grok box restore fails the pixel check. -> list of (source name, box).
    Sources that do not depend on Grok alone: the opening located in the original photo, and the union of that with Grok's box."""
    out = []
    loc = locate_original_opening(original, grok_box) if original else None
    if loc:
        out.append(("opening located in your photo near Grok box", loc))
        u = [min(loc[0], grok_box[0]), min(loc[1], grok_box[1]), max(loc[2], grok_box[2]), max(loc[3], grok_box[3])]
        if any(abs(u[k] - loc[k]) > 0.005 for k in range(4)):
            out.append(("union of located opening and Grok box", [round(v, 4) for v in u]))
        else:
            out.append(("located opening widened", [round(max(0.0, loc[0] - 0.02), 4), round(max(0.0, loc[1] - 0.02), 4),
                                                   round(min(1.0, loc[2] + 0.02), 4), round(min(1.0, loc[3] + 0.02), 4)]))
    return out


OPENING_MATCH_MIN = 0.18


def opening_match(original: bytes, result: bytes, box: list) -> Optional[float]:
    """Round 9: how closely the edges inside box (fractions) of result follow the original photo, from -1 to 1.
    Edit 29 showed Grok can miss a porch window that became doors; restored windows scored 0.24-0.88 here, doors 0.04-0.16.
    Small shifts are searched. None if it cannot be computed."""
    try:
        from PIL import Image, ImageFilter
        S = (640, 424)
        A = Image.open(io.BytesIO(original)).convert("L").resize(S)
        X = Image.open(io.BytesIO(result)).convert("L").resize(S)
        ea = list(A.filter(ImageFilter.FIND_EDGES).getdata())
        ex = list(X.filter(ImageFilter.FIND_EDGES).getdata())
        W, H = S
        x0, y0 = max(2, int(box[0] * W)), max(2, int(box[1] * H))
        x1, y1 = min(W - 2, int(box[2] * W)), min(H - 2, int(box[3] * H))
        if x1 - x0 < 8 or y1 - y0 < 8:
            return None
        ref = [ea[y * W + x] for y in range(y0, y1) for x in range(x0, x1)]
        mr = sum(ref) / len(ref)
        ref = [v - mr for v in ref]
        nr = sum(v * v for v in ref) ** 0.5 + 1e-9
        best = -1.0
        for dy in range(-4, 5):
            for dx in range(-4, 5):
                if not (0 <= x0 + dx and x1 + dx <= W and 0 <= y0 + dy and y1 + dy <= H):
                    continue
                p = [ex[(y + dy) * W + x + dx] for y in range(y0, y1) for x in range(x0, x1)]
                mp = sum(p) / len(p)
                p = [v - mp for v in p]
                den = (sum(v * v for v in p) ** 0.5) * nr + 1e-9
                best = max(best, sum(a * b for a, b in zip(ref, p)) / den)
        return round(best, 3)
    except Exception:
        return None


def find_new_openings(original: bytes, result: bytes, exclude: Optional[list] = None) -> list:
    """Round 10: strong window-like rectangles in the result (framed, darker inside than the wall around) where the original
    photo has no such frame and the edges do not match the original (opening_match < 0.30). Partial boxes of one opening are
    merged. Boxes overlapping exclude (already restored openings) are skipped. -> list of boxes as fractions."""
    try:
        from PIL import Image
        S = (320, 212)
        W, H = S
        A = list(Image.open(io.BytesIO(original)).convert("L").resize(S).getdata())
        B = list(Image.open(io.BytesIO(result)).convert("L").resize(S).getdata())

        def grads(G):
            dx = [0] * (W * H)
            dy = [0] * (W * H)
            for y in range(H):
                for x in range(1, W - 1):
                    dx[y * W + x] = abs(G[y * W + x + 1] - G[y * W + x - 1])
            for y in range(1, H - 1):
                for x in range(W):
                    dy[y * W + x] = abs(G[(y + 1) * W + x] - G[(y - 1) * W + x])
            return dx, dy

        def integ(v):
            I = [[0] * (W + 1) for _ in range(H + 1)]
            for y in range(H):
                rs = 0
                for x in range(W):
                    rs += v[y * W + x]
                    I[y + 1][x + 1] = I[y][x + 1] + rs
            return I

        def mean(I, l, t, r, b):
            l, t, r, b = max(0, l), max(0, t), min(W, r), min(H, b)
            return (I[b][r] - I[t][r] - I[b][l] + I[t][l]) / max(1, (b - t) * (r - l))

        dxb, dyb = grads(B)
        dxa, dya = grads(A)
        vb = [1 if v > 16 else 0 for v in dxb]
        va = [1 if v > 16 else 0 for v in dxa]
        hb = [1 if v > 16 else 0 for v in dyb]
        ha = [1 if v > 16 else 0 for v in dya]
        def dilv(v, d):
            o = list(v)
            for y in range(H):
                for x in range(1, W - 1):
                    o[y * W + x] = max(v[y * W + x - 1], v[y * W + x], v[y * W + x + 1])
            return o

        def dilh(v, d):
            o = list(v)
            for y in range(1, H - 1):
                for x in range(W):
                    o[y * W + x] = max(v[(y - 1) * W + x], v[y * W + x], v[(y + 1) * W + x])
            return o

        vb, va, hb, ha = dilv(vb, dxb), dilv(va, dxa), dilh(hb, dyb), dilh(ha, dya)
        Ivb, Iva, Ihb, Iha = integ(vb), integ(va), integ(hb), integ(ha)
        IB = integ(B)
        found = []
        for w in range(14, 60, 3):
            for h in range(14, 50, 3):
                for t in range(int(0.25 * H), int(0.62 * H) - h, 2):
                    b = t + h
                    for l in range(int(0.03 * W), int(0.97 * W) - w, 2):
                        r = l + w
                        ya, yb = t + h // 6, b - h // 6
                        xa, xb = l + w // 6, r - w // 6
                        sb = (mean(Ivb, l, ya, l + 1, yb) + mean(Ivb, r - 1, ya, r, yb)
                              + mean(Ihb, xa, t, xb, t + 1) + mean(Ihb, xa, b - 1, xb, b)) / 4
                        if sb < 0.7:
                            continue
                        sa = (mean(Iva, l, ya, l + 1, yb) + mean(Iva, r - 1, ya, r, yb)
                              + mean(Iha, xa, t, xb, t + 1) + mean(Iha, xa, b - 1, xb, b)) / 4
                        if sa > 0.45 or sb - sa < 0.35:
                            continue
                        inb = mean(IB, l + 2, t + 2, r - 2, b - 2)
                        ring = (mean(IB, l - 3, t - 3, r + 3, t) + mean(IB, l - 3, b, r + 3, b + 3)
                                + mean(IB, l - 3, t, l, b) + mean(IB, r, t, r + 3, b)) / 4
                        if ring - inb < 20:
                            continue
                        found.append((sb - sa, [l / W, t / H, r / W, b / H]))
        found.sort(key=lambda z: -z[0])
        boxes = []
        for sc, bx in found:
            m = opening_match(original, result, bx)
            if m is None or m >= 0.42:
                continue
            if _open_porch_like(B, bx):
                continue
            if not _framed_pane_appeared(A, B, bx):
                continue
            l0, t0, r0, b0 = int(bx[0] * W), int(bx[1] * H), int(bx[2] * W), int(bx[3] * H)
            vals = [A[y * W + x] for y in range(t0, b0) for x in range(l0, r0)]
            if vals and sum(vals) / len(vals) > 140:
                continue   # the original already has a bright (window) area here, not plain wall or a dark porch
            if any(_overlap(bx, e) > 0.3 for e in (exclude or []) if e):
                continue
            merged = False
            for o in boxes:
                if (_overlap(bx, o) > 0.05 or _near(bx, o)) and max(o[2], bx[2]) - min(o[0], bx[0]) <= 0.2 and max(o[3], bx[3]) - min(o[1], bx[1]) <= 0.2:
                    o[0], o[1], o[2], o[3] = min(o[0], bx[0]), min(o[1], bx[1]), max(o[2], bx[2]), max(o[3], bx[3])
                    merged = True
                    break
            if not merged and len(boxes) < 3:
                boxes.append(list(bx))
        out = []
        for bx in boxes:
            if _open_porch_like(B, bx):
                continue
            if not _framed_pane_appeared(A, B, bx):
                continue
            m = opening_match(original, result, bx)
            if m is not None and m < 0.42 and not any(_overlap(bx, e) > 0.3 for e in (exclude or []) if e):
                out.append([round(v, 4) for v in bx])
        return out
    except Exception:
        return []



def _framed_pane_appeared(A: list, B: list, bx: list) -> bool:
    """Round 13: a real new door or window is a framed dark pane: its frame (outer band) is lighter than its inside, and
    that was not so in the original. On the bungalow's right porch the frame-minus-inside was +27 (edit 29) and +37
    (edit 33) for real new windows/doors, but -20 for edit 36's open porch (false alarm). A and B are 320x212 grey."""
    def fs(G):
        W, H = 320, 212
        x0, y0, x1, y1 = int(bx[0] * W), int(bx[1] * H), int(bx[2] * W), int(bx[3] * H)
        w, h = x1 - x0, y1 - y0
        if w < 6 or h < 6:
            return 0.0
        def m(l, t, r, b):
            l, t, r, b = max(0, l), max(0, t), min(W, r), min(H, b)
            v = [G[y * W + x] for y in range(t, b) for x in range(l, r)]
            return sum(v) / max(1, len(v))
        fx, fy = max(1, int(0.12 * w)), max(1, int(0.12 * h))
        frame = (m(x0, y0, x1, y0 + fy) + m(x0, y1 - fy, x1, y1) + m(x0, y0, x0 + fx, y1) + m(x1 - fx, y0, x1, y1)) / 4
        inside = m(x0 + int(.25 * w), y0 + int(.25 * h), x1 - int(.25 * w), y1 - int(.25 * h))
        return frame - inside
    rb, ra = fs(B), fs(A)
    return rb >= 10 and rb - ra >= 15

def _open_porch_like(B: list, bx: list) -> bool:
    """Round 12: True when the result's spot has few rows crossed by horizontal bars, i.e. an open porch or plain area\n    rather than framed doors/windows. Edits 31 and 36 (open right porch) had 6 and 8 such rows; the new doors/windows on\n    the right porch in edits 29 and 33 had 21 and 14. B is the result as 320x212 grey pixels."""
    W, H = 320, 212
    x0, y0, x1, y1 = int(bx[0] * W), int(bx[1] * H), int(bx[2] * W), int(bx[3] * H)
    x0, y0, x1, y1 = max(1, x0), max(1, y0), min(W - 1, x1), min(H - 1, y1)
    w = x1 - x0
    if w < 6 or y1 - y0 < 6:
        return False
    hc = sum(1 for y in range(y0, y1)
             if sum(1 for x in range(x0, x1) if abs(B[(y + 1) * W + x] - B[(y - 1) * W + x]) > 25) > 0.45 * w)
    return hc < 11


def _overlap(a: list, b: list) -> float:
    """intersection over the smaller box"""
    iw = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    ih = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    small = min((a[2] - a[0]) * (a[3] - a[1]), (b[2] - b[0]) * (b[3] - b[1]))
    return iw * ih / small if small > 0 else 0.0


def _near(a: list, b: list) -> bool:
    gx = max(a[0], b[0]) - min(a[2], b[2])
    gy = max(a[1], b[1]) - min(a[3], b[3])
    return gx < 0.015 and gy < 0.015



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
