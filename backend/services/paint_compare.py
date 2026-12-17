"""v8.68.0: Compare paint colors.

Pick 2 or 3 paint colors (brand codes or names, using the v8.67.0 lookup) for the walls and optionally the trim. The app
queues the SAME view as drafts in each color at morning, noon and sunset light, and shows them as a labeled grid: rows are
the colors, columns are the times of day. Drafts count against the draft limit, never the finals.

Sun direction: the render service's time_of_day presets (morning / midday / golden_hour) set the light color, height and
mood, but the service has no sun-direction (azimuth) input yet, so its sun sits where its own preset puts it. When the user
says which way the front of the house faces, each column also gets a plain note worked out from the real sun path at the
job site (or the Mississippi Gulf Coast) for today's date: "sun on the front", "low, glancing sun" or "front in shade".
"""
from __future__ import annotations

import io
import math
import uuid
from datetime import date, datetime, timezone
from typing import Any, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session, defer

from .. import models as m
from . import operations as ops
from . import paint_colors as pc
from . import rendering

COMPARE_KEY = "_compare"
NOTE = "Screen colors are close but not exact. Always check a real paint chip before you buy."
TIMES = ("morning", "noon", "sunset")
TIME_LABELS = {"morning": "Morning", "noon": "Noon", "sunset": "Sunset"}
TOD_VALUE = {"morning": "morning", "noon": "midday", "sunset": "golden_hour"}   # the render service's own time_of_day presets
# scene -> (walls field, trim field). Only scenes with a time_of_day option and a wall color field.
SCENES = {"exterior_gulf_coast": ("siding_color", "trim_color"), "exterior_commercial": ("facade_color", "trim_color")}
DIRECTIONS = {"N": 0, "NE": 45, "E": 90, "SE": 135, "S": 180, "SW": 225, "W": 270, "NW": 315}
DIR_WORDS = {"N": "north", "NE": "northeast", "E": "east", "SE": "southeast", "S": "south", "SW": "southwest", "W": "west", "NW": "northwest"}
GULF_COAST = (30.40, -88.89)          # Biloxi, MS: used when the job has no site location
MAX_COLORS = 3
UNSUPPORTED = "Compare colors works on house and storefront outside views for now. Pick an outside view to compare paint colors."


# ----------------------------------------------------------------------------- sun path (NOAA-style approximation)
def _compass(az: float) -> str:
    names = ["north", "north-northeast", "northeast", "east-northeast", "east", "east-southeast", "southeast", "south-southeast",
             "south", "south-southwest", "southwest", "west-southwest", "west", "west-northwest", "northwest", "north-northwest"]
    return names[int((az % 360) / 22.5 + 0.5) % 16]


def sun_position(lat: float, day: date, solar_hour: float) -> tuple[float, float]:
    """(azimuth degrees clockwise from north, elevation degrees) at a local SOLAR time on a date."""
    n = day.timetuple().tm_yday
    decl = math.radians(23.44) * math.sin(math.radians(360.0 / 365.0 * (n - 81)))
    ha = math.radians(15.0 * (solar_hour - 12.0))
    la = math.radians(lat)
    sin_el = math.sin(la) * math.sin(decl) + math.cos(la) * math.cos(decl) * math.cos(ha)
    el = math.asin(max(-1.0, min(1.0, sin_el)))
    cos_az = (math.sin(decl) - math.sin(el) * math.sin(la)) / max(1e-9, math.cos(el) * math.cos(la))
    az = math.degrees(math.acos(max(-1.0, min(1.0, cos_az))))
    if ha > 0:
        az = 360.0 - az
    return round(az, 1), round(math.degrees(el), 1)


def _sunset_hour(lat: float, day: date, elev: float = 4.0) -> float:
    """Solar hour (afternoon) when the sun is elev degrees up: the 'just before sunset' light."""
    lo, hi = 12.0, 20.0
    for _ in range(40):
        mid = (lo + hi) / 2
        if sun_position(lat, day, mid)[1] > elev:
            lo = mid
        else:
            hi = mid
    return round(lo, 3)


def sun_notes(front: Optional[str], lat: float, day: date) -> dict:
    """Per time of day: where the sun is and how it hits a front that faces 'front' (or None when unknown)."""
    hours = {"morning": 8.5, "noon": 12.0, "sunset": _sunset_hour(lat, day)}
    fd = DIRECTIONS.get(front) if front else None
    out = {}
    for t, h in hours.items():
        az, el = sun_position(lat, day, h)
        d = {"azimuth": az, "elevation": el, "sun_from": _compass(az)}
        if fd is not None:
            diff = abs((az - fd + 180) % 360 - 180)
            if el <= 0:
                d["front"], d["front_note"] = "shade", "sun is down"
            elif diff <= 60:
                d["front"], d["front_note"] = "sun", "sun on the front"
            elif diff <= 100:
                d["front"], d["front_note"] = "glancing", "low, glancing sun on the front"
            else:
                d["front"], d["front_note"] = "shade", "front in shade"
        d["text"] = f"Sun from the {d['sun_from']}, {round(el)}\u00b0 up" + (f"; {d['front_note']}" if fd is not None else "")
        out[t] = d
    return out


def _site(job) -> tuple[float, str]:
    lat = getattr(job, "site_lat", None)
    if isinstance(lat, (int, float)) and -66 < lat < 66:
        return float(lat), "the job site"
    return GULF_COAST[0], "the Mississippi Gulf Coast"


# ----------------------------------------------------------------------------- colors
def _resolve(text: Any, what: str) -> Optional[dict]:
    s = str(text or "").strip()
    if not s:
        return None
    if s.startswith("#") and len(s) == 7:
        try:
            int(s[1:], 16)
            return {"hex": s.upper(), "label": s.upper(), "brand": False}
        except ValueError:
            pass
    hit = pc.lookup(s)
    if hit and hit.get("status") == "found":
        return {"hex": hit["hex"], "label": hit["label"], "brand": True, "query": s[:80]}
    if hit and hit.get("status") == "not_found":
        raise ops.ValidationError(f"{what}: {hit['message']}")
    raise ops.ValidationError(f"{what}: type a paint brand color, like SW 7029 Agreeable Gray or BM HC-172, or a #RRGGBB color")


def _colors(colors: Any) -> list[dict]:
    if not isinstance(colors, list):
        raise ops.ValidationError("Pick 2 or 3 paint colors to compare")
    out = []
    for i, c in enumerate(colors[:MAX_COLORS + 2], 1):
        c = c if isinstance(c, dict) else {"wall": c}
        wall = _resolve(c.get("wall") or c.get("walls"), f"Color {i} walls")
        if not wall:
            continue
        trim = _resolve(c.get("trim"), f"Color {i} trim")
        label = wall["label"] + (f" with {trim['label']} trim" if trim else "")
        out.append({"wall": wall, "trim": trim, "label": label})
    if not out:
        raise ops.ValidationError("Pick 2 or 3 paint colors to compare, like SW 7029 Agreeable Gray")
    if len(out) > MAX_COLORS:
        raise ops.ValidationError("Compare up to 3 colors at a time. Pick your top 3 and compare again for the rest")
    return out


def _times(times: Any) -> list[str]:
    t = [str(x).lower() for x in (times or TIMES)]
    t = [x for x in TIMES if x in t]
    if not t:
        raise ops.ValidationError("Pick at least one time of day: morning, noon or sunset")
    return t


def _fits(n_colors: int, times: list, left: int) -> list[dict]:
    """Smaller comparisons that fit in 'left' drafts, best first: keep every color with fewer times (sunset first), then fewer colors."""
    pri = [t for t in ("sunset", "noon", "morning") if t in times]
    out, seen = [], set()
    for nc in range(n_colors, 0, -1):
        for nt in range(len(pri), 0, -1):
            if nc * nt <= left and (nc, nt) != (n_colors, len(times)):
                keep = [t for t in TIMES if t in pri[:nt]]
                k = (nc, tuple(keep))
                if k in seen:
                    continue
                seen.add(k)
                out.append({"colors": nc, "times": keep, "drafts": nc * nt,
                            "label": f"{nc} color{'s' if nc > 1 else ''} at {', '.join(TIME_LABELS[x].lower() for x in keep)}"})
                break
    out.sort(key=lambda x: (-x["drafts"], -x["colors"]))
    return out[:3]


# ----------------------------------------------------------------------------- plan / start
def plan(db: Session, p, *, job_id, scene_type: str, colors: Any, times: Any = None, front_faces: Optional[str] = None) -> dict:
    """What a comparison would make and whether it fits the tester's draft limit. Changes nothing."""
    try:
        job = ops.get_job(db, p.company_id, int(job_id))
    except (TypeError, ValueError):
        raise ops.ValidationError("Pick the job first") from None
    from . import tester_feedback
    tester_feedback.check_job_access(db, p, job.id)
    if scene_type not in SCENES:
        raise ops.ValidationError(UNSUPPORTED)
    cl, tl = _colors(colors), _times(times)
    front = str(front_faces or "").upper().strip() or None
    if front and front not in DIRECTIONS:
        raise ops.ValidationError("Front faces: pick N, NE, E, SE, S, SW, W or NW (or leave it blank if you're not sure)")
    lat, where = _site(job)
    sun = sun_notes(front, lat, date.today())
    need = len(cl) * len(tl)
    st = tester_feedback.cap_status(db, p)
    out = {"ok": True, "fits": True, "drafts_needed": need, "finals_needed": 0, "colors": cl, "times": tl,
           "time_labels": [TIME_LABELS[t] for t in tl], "front_faces": front, "sun": {t: sun[t] for t in tl}, "sun_where": where,
           "sun_direction_note": ("The render's sun uses the render program's standard light for each time of day. "
                                  "The sun notes come from your house's real direction" if front else
                                  "Tell us which way the front of the house faces to see where the sun hits at each time of day"),
           "note": NOTE, "tester": bool(st.get("tester")), "message": f"This makes {need} drafts. Drafts are quick and don't use your finals."}
    if st.get("tester"):
        left = int(st.get("drafts_left") or 0)
        out["drafts_left"] = left
        if need > left:
            out["fits"] = False
            sugg = _fits(len(cl), tl, left)
            out["suggestions"] = sugg
            msg = f"This comparison needs {need} drafts, and you have {left} left right now."
            if sugg:
                msg += f" How about {sugg[0]['label']} ({sugg[0]['drafts']} drafts)?"
            if st.get("next_draft_ct"):
                msg += f" More drafts free up at {st['next_draft_ct']}."
            if st.get("bonus_available"):
                msg += " You can also tap 'Need more?' for bonus drafts."
            out["message"] = msg
    return out


def start(db: Session, p, actor: str, channel: str, *, job_id, scene_type: str, colors: Any, times: Any = None,
          front_faces: Optional[str] = None, options: Optional[dict] = None, note: Optional[str] = None) -> dict:
    """Queue the comparison as drafts. A comparison that doesn't fit the draft limit comes back as a friendly plan with
    smaller choices (ok false, nothing queued) - never a hard error."""
    pl = plan(db, p, job_id=job_id, scene_type=scene_type, colors=colors, times=times, front_faces=front_faces)
    if not pl["fits"]:
        return {**pl, "ok": False, "queued": 0, "group": None}
    wall_f, trim_f = SCENES[scene_type]
    base = {k: v for k, v in (options or {}).items() if not str(k).startswith("_") and k not in (wall_f, "time_of_day")}
    group = uuid.uuid4().hex[:12]
    made, stopped = [], None
    for ci, c in enumerate(pl["colors"]):
        for t in pl["times"]:
            opts = dict(base)
            opts[wall_f] = c["wall"]["query"] if c["wall"]["brand"] else c["wall"]["hex"]
            if c["trim"]:
                opts[trim_f] = c["trim"]["query"] if c["trim"]["brand"] else c["trim"]["hex"]
            opts["time_of_day"] = TOD_VALUE[t]
            opts[COMPARE_KEY] = {"group": group, "row": ci, "color": c["label"], "time": t, "front_faces": pl["front_faces"],
                                 "sun": pl["sun"][t]["text"], "colors": len(pl["colors"]), "times": pl["times"]}
            label = f"{c['label']}, {TIME_LABELS[t].lower()}"
            try:
                r = rendering.start_draft(db, p, actor, channel, job_id=job_id, scene_type=scene_type, options=opts,
                                          note=("Compare colors: " + label + (f". {note}" if note else ""))[:300])
            except ops.ConflictError as e:                     # the limit filled up part way: keep what was queued
                stopped = str(e)
                break
            made.append(r["id"])
        if stopped:
            break
    msg = f"Comparing {len(pl['colors'])} color{'s' if len(pl['colors']) > 1 else ''} at {len(pl['times'])} time{'s' if len(pl['times']) > 1 else ''} of day: {len(made)} drafts queued."
    if stopped:
        msg = f"{len(made)} of {pl['drafts_needed']} drafts were queued before the draft limit filled up. " + stopped
    return {**pl, "ok": bool(made), "group": group, "queued": len(made), "render_ids": made, "message": msg}


# ----------------------------------------------------------------------------- the grid
def _rows_for(db: Session, p, group: str) -> list[m.RenderJob]:
    q = select(m.RenderJob).options(defer(m.RenderJob.image_bytes)).where(
        m.RenderJob.company_id == p.company_id, m.RenderJob.stage == "draft").order_by(m.RenderJob.id.desc()).limit(600)
    from . import tester_feedback
    rows = []
    for r in db.scalars(q):
        tag = (r.options or {}).get(COMPARE_KEY)
        if isinstance(tag, dict) and tag.get("group") == group:
            try:
                tester_feedback.check_render_access(db, p, r)
            except ops.ServiceError:
                continue
            rows.append(r)
    if not rows:
        raise ops.NotFoundError("That color comparison wasn't found")
    return sorted(rows, key=lambda r: r.id)


def grid(db: Session, p, group: str) -> dict:
    rows = _rows_for(db, p, group)
    try:
        rendering._poll_open(db, rows)
    except Exception:                                      # noqa: BLE001 - a slow service never breaks the grid view
        pass
    tag0 = rows[0].options[COMPARE_KEY]
    times = [t for t in TIMES if any(r.options[COMPARE_KEY].get("time") == t for r in rows)]
    colors: dict[int, str] = {}
    cells: dict[tuple, dict] = {}
    sun: dict[str, str] = {}
    for r in rows:
        tag = r.options[COMPARE_KEY]
        colors.setdefault(int(tag.get("row") or 0), tag.get("color") or "")
        sun.setdefault(tag.get("time"), tag.get("sun") or "")
        cells[(int(tag.get("row") or 0), tag.get("time"))] = {
            "render_id": r.id, "status": r.status, "error": r.error if r.status == "failed" else None,
            "image_url": f"/v1/renders/{r.id}/image" if r.status == "succeeded" else None,
            "label": f"{tag.get('color')}, {TIME_LABELS.get(tag.get('time'), tag.get('time'))}".replace(", Morning", ", morning")
                     .replace(", Noon", ", noon").replace(", Sunset", ", sunset")}
    out_rows = [{"color": colors[i], "cells": [cells.get((i, t)) for t in times]} for i in sorted(colors)]
    done = sum(1 for c in cells.values() if c["status"] in rendering.TERMINAL)
    return {"group": group, "job_id": rows[0].job_id, "scene_type": rows[0].scene_type, "front_faces": tag0.get("front_faces"),
            "times": times, "time_labels": [TIME_LABELS[t] for t in times], "sun": [sun.get(t, "") for t in times], "rows": out_rows,
            "total": len(cells), "done": done, "finished": done == len(cells),
            "grid_url": f"/v1/paint-compare/{group}/grid.png", "note": NOTE}


def _font(size: int):
    from PIL import ImageFont
    for f in ("DejaVuSans.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "Arial.ttf"):
        try:
            return ImageFont.truetype(f, size)
        except OSError:
            continue
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def _wrap(draw, text: str, font, width: int) -> list[str]:
    words, lines, cur = (text or "").split(), [], ""
    for w in words:
        t = (cur + " " + w).strip()
        if draw.textlength(t, font=font) <= width or not cur:
            cur = t
        else:
            lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    return lines


def grid_png(db: Session, p, group: str, cell_w: int = 480) -> bytes:
    """One labeled picture of the whole comparison (rows = colors, columns = times of day). No logos or company names."""
    from PIL import Image, ImageDraw
    g = grid(db, p, group)
    cell_w = max(240, min(int(cell_w), 960))
    cell_h = cell_w * 9 // 16
    lab_w, head_h, cap_h, pad, foot_h = 230, 64, 30, 10, 44
    nt, nr = len(g["times"]), len(g["rows"])
    W = lab_w + nt * (cell_w + pad) + pad
    H = head_h + nr * (cell_h + cap_h + pad) + foot_h
    im = Image.new("RGB", (W, H), (250, 248, 244))
    dr = ImageDraw.Draw(im)
    fb, fs, fx = _font(20), _font(15), _font(13)
    for j, t in enumerate(g["time_labels"]):
        x = lab_w + pad + j * (cell_w + pad)
        dr.text((x, 10), t, fill=(20, 30, 50), font=fb)
        for k, ln in enumerate(_wrap(dr, g["sun"][j], fx, cell_w)[:2]):
            dr.text((x, 36 + k * 15), ln, fill=(90, 90, 90), font=fx)
    ids = [c["render_id"] for row in g["rows"] for c in row["cells"] if c and c["status"] == "succeeded"]
    pics = {r.id: r for r in db.scalars(select(m.RenderJob).where(m.RenderJob.id.in_(ids)))} if ids else {}
    for i, row in enumerate(g["rows"]):
        y = head_h + i * (cell_h + cap_h + pad)
        for k, ln in enumerate(_wrap(dr, row["color"], fs, lab_w - 20)[:5]):
            dr.text((12, y + 8 + k * 19), ln, fill=(20, 30, 50), font=fs)
        for j, c in enumerate(row["cells"]):
            x = lab_w + pad + j * (cell_w + pad)
            box = (x, y, x + cell_w, y + cell_h)
            r = pics.get(c["render_id"]) if c else None
            if r is not None and r.image_bytes:
                try:
                    src = Image.open(io.BytesIO(r.image_bytes)).convert("RGB")
                    im.paste(src.resize((cell_w, cell_h)), (x, y))
                except Exception:                          # noqa: BLE001
                    r = None
            if r is None or not r.image_bytes:
                dr.rectangle(box, fill=(228, 224, 216))
                st = (c or {}).get("status") or "missing"
                dr.text((x + 14, y + cell_h // 2 - 8), {"queued": "Waiting in line", "running": "Rendering now",
                                                         "failed": "Didn't render"}.get(st, st), fill=(90, 90, 90), font=fs)
            if c:
                dr.text((x, y + cell_h + 6), c["label"], fill=(40, 40, 40), font=fx)
    dr.text((12, H - foot_h + 14), NOTE, fill=(90, 90, 90), font=fs)
    buf = io.BytesIO()
    im.save(buf, "PNG", optimize=True)
    return buf.getvalue()
