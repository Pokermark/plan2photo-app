"""Phase 35 (v8.19.0): Rendering tab - photoreal renderings for a job from the company's own render service
(arch-render-plugin on Railway: Blender + Cycles). No AI is needed: pick options from dropdowns, Make Draft (fast, low
resolution), look at it, then Approve & make Final (1920x1080 Full HD). Mark's rule: a final only ever runs from an
approved, finished draft, with the SAME options - never as a first pass - to save render cost.

The dropdowns come from the service's own GET /v1/presets (scene types, option lists, number ranges), so the tab always
offers exactly what the deployed service accepts. Only the draft / final size and samples are set here.

Render service API (arch-render-plugin api/main.py): X-API-Key auth on /v1; POST /v1/renders {scene_type, spec, sync}
-> job (queued / running / succeeded / failed); GET /v1/renders/{id}; GET /v1/renders/{id}/image (PNG).
Not offered (so not in the tab; v8.26.1 reads drawings into the fields and sends custom work to Chief of Staff): exact drawing tracing, custom shapes, cancel, a progress
percentage or a cost figure. _call() is the only network call in this module; tests replace it.

Config (Railway variables on contractor-ops-app): ARCH_RENDER_API_KEY (required), ARCH_RENDER_URL (optional).
"""
from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from typing import Any, Optional

from sqlalchemy import func, select
from sqlalchemy.orm import Session, defer

from .. import models as m
from . import color_schemes
from . import operations as ops

DEFAULT_URL = "https://arch-render-plugin-production.up.railway.app"
HTTP_TIMEOUT = 30
PRESET_TTL = 600
# Two-stage workflow (architectural-rendering-assets skill, plugin v0.4.0 quality presets): draft 1280x720 / 16 samples
# (v8.29.1, Mark's rule; was 800x450), final 1920x1080 / 128 samples. Only the keys the deployed service's schema has are sent.
STAGES = {
    "draft": {"quality": "draft", "resolution_x": 1280, "resolution_y": 720, "samples": 16, "adaptive_threshold": 0.08},
    "final": {"quality": "final", "resolution_x": 1920, "resolution_y": 1080, "samples": 128, "adaptive_threshold": 0.025},
}
CONTROLLED = {"palette", "quality", "resolution_x", "resolution_y", "samples", "adaptive_threshold", "device"}
TERMINAL = ("succeeded", "failed")
SCENE_LABELS = {"exterior_gulf_coast": "Exterior - Gulf Coast home", "interior_kitchen": "Interior - Kitchen",
                "interior_bathroom": "Interior - Bathroom", "interior_living_room": "Interior - Living room",
                "backyard_pool": "Backyard - Pool & landscape", "exterior_commercial": "Exterior - Commercial building",
                "interior_commercial": "Interior - Commercial space"}
EXTERIOR_SCENES = ("backyard_pool",)          # outdoor scenes whose key does not start with "exterior"
GROUP_OF = {"camera_preset": "Camera & light", "time_of_day": "Camera & light", "lighting_mood": "Camera & light",
            "lighting_preset": "Camera & light", "seed": "Camera & light",
            # v8.21.0 backyard pool scene (render service v0.5.0)
            "pool_shape": "Pool", "pool_feature": "Pool", "interior_finish": "Pool", "waterline_tile": "Pool", "coping": "Pool",
            "pool_length_ft": "Pool", "pool_width_ft": "Pool",
            "deck_material": "Hardscape & rocks", "deck_width_ft": "Hardscape & rocks", "rock_feature": "Hardscape & rocks", "retaining_wall": "Hardscape & rocks",
            "landscaping_density": "Landscaping", "bed_cover": "Landscaping",
            "lawn_style": "Landscaping", "grass_density": "Landscaping",
            # v8.22.0 lighting + fire / water features (render service v0.5.1)
            "landscape_lighting": "Lighting", "pool_led": "Lighting", "lit_water_feature": "Lighting", "step_bench_lights": "Lighting",
            "deck_path_lights": "Lighting", "tree_uplights": "Lighting", "string_lights": "Lighting",
            "fire_feature": "Fire & water features", "water_feature": "Fire & water features", "spa_spillover": "Fire & water features"}
GROUP_ORDER = {"Pool": 0, "Hardscape & rocks": 1, "Fire & water features": 2, "Landscaping": 3, "Lighting": 4, "Style & materials": 5,
               "Camera & light": 6, "Size": 7}
FIELD_LABELS = {"pool_feature": "Spa / tanning ledge", "rock_feature": "Rocks / grotto", "interior_finish": "Pool interior finish",
                "landscaping_density": "Landscaping density", "bed_cover": "Bed cover (pine straw, mulch, river rock)",
                "landscape_lighting": "Landscape lighting (master switch)", "pool_led": "In-pool LED light color",
                "lit_water_feature": "Lit waterfall / grotto", "step_bench_lights": "Step & bench lights", "deck_path_lights": "Deck & path lights",
                "tree_uplights": "Palm & tree uplights", "string_lights": "String / cafe lights", "fire_feature": "Fire feature",
                "water_feature": "Water feature (arcs, jets, descents)", "spa_spillover": "Spa spills over into the pool", "deck_material": "Deck material", "deck_width_ft": "Deck width (ft)"}
NOT_SUPPORTED = ("Copying a drawing exactly (the app reads sizes, colors and materials from a sketch, photo or plan page and fills the options; it does not trace the drawing's exact shape)",
                 "One-off shapes and features the options don't cover, like a cupola or a curved wall (ask Chief of Staff for a custom rendering)",
                 "Cancel a render once it starts", "A progress percentage or a cost per render")
NO_KEY = ("The render service is not connected. In Railway open contractor-ops-app > Variables and add "
          "ARCH_RENDER_API_KEY (the same key the arch-render-plugin service uses). Nothing was rendered.")

_presets_cache: dict[str, Any] = {"at": 0.0, "data": None}


class RenderServiceError(ops.ServiceError):
    status_code = 502


class NotConfigured(ops.ServiceError):
    status_code = 503


def base_url() -> str:
    return (os.environ.get("ARCH_RENDER_URL") or DEFAULT_URL).rstrip("/")


def configured() -> bool:
    return bool(os.environ.get("ARCH_RENDER_API_KEY"))


def _call(method: str, path: str, payload: Optional[dict] = None, raw: bool = False, timeout: int = HTTP_TIMEOUT):
    """One HTTP call to the render service: returns parsed JSON, or (bytes, mime) when raw. The only network call here."""
    if method == "POST" and path == "/v1/renders":
        from .try_guest import GUEST as _G, shrink_render_payload as _shrink   # v8.71.0: free-try guests get preview size only
        if _G.get():
            payload = _shrink(payload)
    headers = {"X-API-Key": os.environ.get("ARCH_RENDER_API_KEY", "")}
    data = None
    if payload is not None:
        data, headers["Content-Type"] = json.dumps(payload).encode("utf-8"), "application/json"
    req = urllib.request.Request(base_url() + path, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read()
            return (body, resp.headers.get("Content-Type") or "image/png") if raw else json.loads(body.decode("utf-8"))
    except urllib.error.HTTPError as exc:
        try:
            detail = json.loads(exc.read().decode("utf-8")).get("detail")
        except Exception:
            detail = exc.reason
        if exc.code == 401:
            raise RenderServiceError("The render service did not accept the key (ARCH_RENDER_API_KEY) - check it in Railway") from None
        if exc.code == 404:
            raise ops.NotFoundError("The render service does not have that render any more") from None
        if exc.code == 422:
            raise ops.ValidationError(f"The render service refused these options: {str(detail)[:400]}") from None
        raise RenderServiceError(f"The render service answered {exc.code}: {str(detail)[:300]}") from None
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise RenderServiceError(f"Could not reach the render service: {getattr(exc, 'reason', exc)}") from None
    except ValueError:
        raise RenderServiceError("The render service sent an unreadable reply") from None


def _need_key() -> None:
    if not configured():
        raise NotConfigured(NO_KEY)


def _raw_presets(force: bool = False) -> dict:
    _need_key()
    now = time.time()
    if force or not _presets_cache["data"] or now - _presets_cache["at"] > PRESET_TTL:
        _presets_cache["data"], _presets_cache["at"] = _call("GET", "/v1/presets"), now
    return _presets_cache["data"]


def clear_cache() -> None:
    _presets_cache.update(at=0.0, data=None)


# ----------------------------------------------------------------------------- dropdowns from the service's schema
def _words(name: str) -> str:
    s = re.sub(r"_(ft|in)$", r" (\1)", name).replace("_", " ").strip()
    return s[:1].upper() + s[1:]


def _asset_names(raw: dict) -> dict[str, str]:
    out = {}
    for group in (raw.get("curated_assets") or {}).values():
        if isinstance(group, dict):
            for code, info in group.items():
                if isinstance(info, dict) and info.get("name"):
                    out[code] = info["name"]
    return out


def _opt_label(v, assets: dict) -> str:
    if isinstance(v, bool):
        return "Yes" if v else "No"
    if isinstance(v, (int, float)):
        return str(v)
    if v in assets:
        return f"{v} - {assets[v]}"
    if v == "parametric":
        return "Built-in (parametric)"
    if v == "none":
        return "None"
    s = str(v).replace("_", " ").strip()
    return s[:1].upper() + s[1:]


def _enum(d: dict) -> Optional[list]:
    if "enum" in d:
        return list(d["enum"])
    for alt in d.get("anyOf") or []:
        if "enum" in alt:
            return list(alt["enum"]) + ([None] if any(a.get("type") == "null" for a in d["anyOf"]) else [])
    if d.get("const") is not None:
        return [d["const"]]
    return None


# v8.26.1: swatches. The render service's own hex values (raw named_colors, or raw swatches: name -> "#hex" or
# {"hex": "#...", "swatch" | "thumbnail" | "image": url}) win; this table only fills in names the service gives no hex for.
SWATCH_FALLBACK = {
    "standing_seam_charcoal": "#3A3D40", "galvalume": "#B7BBBC", "bronze": "#5A4632", "dark_bronze": "#3B3129", "burnished_slate": "#4A4843",
    "polar_white": "#F0F0EA", "light_stone": "#D6CDB7", "ash_gray": "#A9AAA5", "rustic_red": "#7A2B22", "saddle_tan": "#A88B63",
    "hunter_green": "#2C4535", "ocean_blue": "#2E5E86", "clear_anodized": "#C9CCCF", "black": "#1A1A1A", "white": "#F4F4F0",
    "brick_red": "#9B4A38", "brick_tan": "#B89A74", "stucco": "#D9CFBC", "stacked_stone": "#8E8575", "split_face_block": "#A29D93",
    "natural_oak": "#B08A5B", "charcoal": "#3A3D40", "navy": "#1F2C44", "sage": "#9AA88E", "sea_salt": "#DDE3DF", "greige": "#B9B3A7",
    "architectural_asphalt_shingle": "#4B4A48", "asphalt_shingle": "#4B4A48", "composition_shingle": "#4B4A48",
}
_HEX = re.compile(r"^#[0-9A-Fa-f]{3,8}$")
_IMG = re.compile(r"^(https?://|data:image/(png|jpeg|webp|gif);base64,|/)[^\s\"'<>()]+$")


def swatch_for(value, raw: dict) -> Optional[dict]:
    """{"hex": "#RRGGBB", "swatch": image url or None} for a color / material option, else None."""
    if not isinstance(value, str) or not value:
        return None
    if _HEX.match(value):
        return {"hex": value.upper(), "swatch": None}
    for src in (raw.get("swatches"), raw.get("named_colors")):
        v = src.get(value) if isinstance(src, dict) else None
        if isinstance(v, dict):
            h = v.get("hex") or v.get("color")
            img = v.get("swatch") or v.get("thumbnail") or v.get("image")
            if (isinstance(h, str) and _HEX.match(h)) or (isinstance(img, str) and _IMG.match(img)):
                return {"hex": h.upper() if isinstance(h, str) and _HEX.match(h) else None, "swatch": img if isinstance(img, str) and _IMG.match(img) else None}
        elif isinstance(v, str) and _HEX.match(v):
            return {"hex": v.upper(), "swatch": None}
    h = SWATCH_FALLBACK.get(value)
    return {"hex": h, "swatch": None} if h else None


def _group_swatch(raw: dict, scene: Optional[dict], field: Optional[str], value) -> Optional[dict]:
    """v0.11.0 render service: color_groups[group] = [{value,label,hex,swatch,finish}], scene color_options[field] = group."""
    if not isinstance(value, str) or not value:
        return None
    groups = raw.get("color_groups")
    if not isinstance(groups, dict):
        return None
    names = []
    co = (scene or {}).get("color_options") or {}
    if field and isinstance(co, dict) and co.get(field):
        names.append(co[field])
    names += [g for g in groups if g not in names]
    for g in names:
        for it in groups.get(g) or []:
            if isinstance(it, dict) and it.get("value") == value:
                h, img = it.get("hex"), it.get("swatch")
                if (isinstance(h, str) and _HEX.match(h)) or (isinstance(img, str) and _IMG.match(img)):
                    return {"hex": h.upper() if isinstance(h, str) and _HEX.match(h) else None,
                            "swatch": img if isinstance(img, str) and _IMG.match(img) else None,
                            "label": it.get("label") if isinstance(it.get("label"), str) else None}
    return None


def _opt(value, label, raw: dict, scene: Optional[dict] = None, field: Optional[str] = None) -> dict:
    o = {"value": value, "label": label}
    sw = _group_swatch(raw, scene, field, value) or swatch_for(value, raw)
    if sw and sw.get("label") and value is not None and label == _opt_label(value, {}):
        o["label"] = sw["label"]
    if sw:
        o["hex"], o["swatch"] = sw["hex"], sw["swatch"]
    return o


def _fields(scene: dict, raw: dict) -> list[dict]:
    assets, colors = _asset_names(raw), list((raw.get("named_colors") or {}).keys())
    props = (scene.get("json_schema") or {}).get("properties") or {}
    defaults = scene.get("defaults") or {}
    out = []
    for name, d in props.items():
        if name in CONTROLLED:
            continue
        f = {"name": name, "label": FIELD_LABELS.get(name) or _words(name), "help": d.get("description") or "", "default": defaults.get(name, d.get("default")),
             "group": GROUP_OF.get(name) or ("Size" if name.endswith(("_ft", "_in")) or name in ("stories", "roof_pitch") else "Style & materials")}
        ev = _enum(d)
        if ev is not None:
            f.update(kind="select", options=[_opt(v, _opt_label(v, assets) if v is not None else "Automatic (from the choice above)", raw, scene, name) for v in ev])
            if sum(1 for o in f["options"] if o.get("hex") or o.get("swatch")) < max(2, len(f["options"]) // 2):
                f["options"] = [{"value": o["value"], "label": o["label"]} for o in f["options"]]          # not a color-ish list
        elif d.get("type") == "boolean":
            f.update(kind="select", options=[{"value": True, "label": "Yes"}, {"value": False, "label": "No"}])
        elif d.get("type") in ("integer", "number"):
            f.update(kind="number", min=d.get("minimum"), max=d.get("maximum"), step=1 if d["type"] == "integer" else 0.5)
        elif (d.get("type") == "string" or any(a.get("type") == "string" for a in d.get("anyOf") or [])) and name.endswith("_color"):
            nullable = d.get("type") != "string"
            f.update(kind="color", options=([{"value": None, "label": "Automatic (from the choice above)"}] if nullable else []) +
                     [_opt(c, _words(c), raw, scene, name) for c in colors])
        else:
            continue                                                      # nothing else is offered in the tab
        if name == "seed":
            f.update(label="Variation number", help="Change it for a different landscaping / prop arrangement", group="Camera & light")
        out.append(f)
    return sorted(out, key=lambda f: GROUP_ORDER.get(f["group"], 5))


def options() -> dict:
    """What the Rendering tab shows: connected or not, scene types and every option the deployed service accepts."""
    base = {"configured": configured(), "service_url": base_url(), "stages": {k: f"{v['resolution_x']}x{v['resolution_y']}" for k, v in STAGES.items()},
            "not_supported": list(NOT_SUPPORTED)}
    if not configured():
        return {**base, "ok": False, "message": NO_KEY, "scenes": []}
    try:
        raw = _raw_presets()
    except ops.ServiceError as e:
        return {**base, "ok": False, "message": str(e), "scenes": []}
    scenes = [{"key": k, "label": SCENE_LABELS.get(k, _words(k)), "kind": "exterior" if k.startswith("exterior") or k in EXTERIOR_SCENES else "interior",
               "description": v.get("description") or "", "fields": _fields(v, raw)} for k, v in (raw.get("scene_types") or {}).items()]
    for sc in scenes:
        sc["schemes"] = color_schemes.schemes_for(sc["key"], sc["fields"], raw)
    return {**base, "ok": True, "message": "", "scenes": scenes}


def _scene(raw: dict, scene_type: str) -> dict:
    sc = (raw.get("scene_types") or {}).get(scene_type)
    if not sc:
        raise ops.ValidationError("scene_type must be one of: " + ", ".join(SCENE_LABELS.get(k, k) for k in (raw.get("scene_types") or {})))
    return sc


def clean_options(raw: dict, scene_type: str, opts: Optional[dict]) -> dict:
    """Keep only options the service's schema has, with the right types and inside its ranges (dropdown values arrive as text)."""
    sc = _scene(raw, scene_type)
    props = (sc.get("json_schema") or {}).get("properties") or {}
    colors = set((raw.get("named_colors") or {}).keys())
    out: dict[str, Any] = {}
    paint: dict[str, str] = {}
    prev_paint = (opts or {}).get(PAINT_KEY) if isinstance((opts or {}).get(PAINT_KEY), dict) else {}
    for k, v in (opts or {}).items():
        if k in CONTROLLED or v in ("", None) or k == PAINT_KEY:
            continue
        if k == COMPARE_KEY:                                                      # v8.68.0: Compare colors tag (app-side only)
            if isinstance(v, dict):
                out[COMPARE_KEY] = {str(a)[:40]: b for a, b in list(v.items())[:20]}
            continue
        d = props.get(k)
        if d is None:
            raise ops.ValidationError(f"'{_words(k)}' is not an option for {SCENE_LABELS.get(scene_type, scene_type)}")
        ev = _enum(d)
        if ev is not None:
            match = [e for e in ev if e is not None and str(e).lower() == str(v).lower()]
            if not match:
                raise ops.ValidationError(f"{_words(k)}: pick one of the listed choices")
            out[k] = match[0]
        elif d.get("type") == "boolean":
            out[k] = v if isinstance(v, bool) else str(v).lower() in ("true", "1", "yes")
        elif d.get("type") in ("integer", "number"):
            try:
                n = float(v)
            except (TypeError, ValueError):
                raise ops.ValidationError(f"{_words(k)} must be a number") from None
            lo, hi = d.get("minimum"), d.get("maximum")
            if (lo is not None and n < lo) or (hi is not None and n > hi):
                raise ops.ValidationError(f"{_words(k)} must be between {lo} and {hi}")
            out[k] = int(n) if d["type"] == "integer" else n
        elif (d.get("type") == "string" or any(a.get("type") == "string" for a in d.get("anyOf") or [])) and k.endswith("_color"):
            s = str(v).strip()
            if s not in colors and not re.fullmatch(r"#[0-9A-Fa-f]{6}", s):
                from . import paint_colors as pc                                  # v8.67.0: paint brand colors
                hit = pc.lookup(s) if not s.startswith("#") else None
                if hit and hit["status"] == "found":
                    out[k] = hit["hex"]
                    paint[k] = hit["label"]
                    continue
                if hit and hit["status"] == "not_found":
                    raise ops.ValidationError(f"{_words(k)}: {hit['message']}")
                raise ops.ValidationError(f"{_words(k)}: pick a listed color, a paint brand color (like SW 7029) or enter #RRGGBB")
            out[k] = s
            if s.startswith("#") and isinstance(prev_paint.get(k), str):        # a saved brand label stays while the hex is unchanged
                from . import paint_colors as pc
                lab = pc.lookup(prev_paint[k])
                if lab and lab["status"] == "found" and lab["hex"].upper() == s.upper():
                    paint[k] = lab["label"]
        else:
            raise ops.ValidationError(f"'{_words(k)}' can't be set from the Rendering tab")
    if paint:
        out[PAINT_KEY] = paint                                                   # kept with the draft; never sent to the service
    return out


PAINT_KEY = "_paint"          # v8.67.0: {color field: "SW 7029 Agreeable Gray"} stored in the draft's options
COMPARE_KEY = "_compare"      # v8.68.0: Compare colors group / row / time stored in the draft's options


def stage_spec(raw: dict, scene_type: str, opts: dict, stage: str) -> dict:
    props = (_scene(raw, scene_type).get("json_schema") or {}).get("properties") or {}
    return {**{k: v for k, v in opts.items() if not str(k).startswith("_")}, **{k: v for k, v in STAGES[stage].items() if k in props}}


# ----------------------------------------------------------------------------- render jobs
def _iso(d: Optional[datetime]) -> Optional[str]:
    return d.replace(tzinfo=d.tzinfo or timezone.utc).isoformat() if d else None


def _avg_seconds(db: Session, cid: int, stage: str) -> Optional[float]:
    v = db.scalar(select(func.avg(m.RenderJob.render_seconds)).where(
        m.RenderJob.company_id == cid, m.RenderJob.stage == stage, m.RenderJob.status == "succeeded", m.RenderJob.render_seconds.is_not(None)))
    return round(float(v), 1) if v else None


def serialize(r: m.RenderJob, job: Optional[m.Job] = None, final_of: Optional[dict] = None, avg: Optional[float] = None) -> dict:
    job = job or r.job
    now = datetime.now(timezone.utc)
    started = r.created_at.replace(tzinfo=r.created_at.tzinfo or timezone.utc) if r.created_at else None
    out = {"id": r.id, "job_id": r.job_id, "job_number": job.job_number if job else None, "job_name": job.name if job else None,
           "stage": r.stage, "draft_id": r.draft_id, "scene_type": r.scene_type, "scene_label": SCENE_LABELS.get(r.scene_type, _words(r.scene_type)),
           "options": r.options or {}, "note": r.note, "status": r.status, "error": r.error, "width": r.width, "height": r.height,
           "render_seconds": r.render_seconds, "created_by": r.created_by, "channel": r.channel, "created_at": _iso(r.created_at),
           "finished_at": _iso(r.finished_at), "approved_by": r.approved_by, "approved_at": _iso(r.approved_at), "photo_id": r.photo_id,
           "elapsed_s": round((now - started).total_seconds()) if started and r.status not in TERMINAL else None,
           "typical_s": avg, "image_url": f"/v1/renders/{r.id}/image" if r.status == "succeeded" else None,
           "download_url": f"/v1/renders/{r.id}/image?download=1" if r.status == "succeeded" else None,
           "revision_of": r.revision_of, "edits": r.edits}
    if r.stage == "draft":
        out["final"] = final_of
    return out


def _get(db: Session, cid: int, render_id: int) -> m.RenderJob:
    r = db.get(m.RenderJob, render_id)
    if r is None or r.company_id != cid:
        raise ops.NotFoundError("Rendering not found")
    return r


def _get_for(db: Session, p, render_id: int) -> m.RenderJob:
    """v8.30.0: like _get, plus tester isolation (a tester only reaches renders on their own private projects; company
    logins never reach a tester's renders)."""
    r = _get(db, p.company_id, render_id)
    from . import tester_feedback
    tester_feedback.check_render_access(db, p, r)
    return r


def _final_for(db: Session, draft: m.RenderJob) -> Optional[m.RenderJob]:
    return db.scalar(select(m.RenderJob).options(defer(m.RenderJob.image_bytes)).where(
        m.RenderJob.draft_id == draft.id, m.RenderJob.status != "failed").order_by(m.RenderJob.id.desc()))


def edited_spec(spec: dict, stage: str, size: Optional[tuple] = None) -> dict:
    """v8.29.1: an edited scene (from POST /v1/scenes/edit) with this stage's quality settings (and an optional draft size)."""
    out = {k: v for k, v in (spec or {}).items() if k not in STAGES[stage]}
    out.update(STAGES[stage])
    if size and stage == "draft":
        out["resolution_x"], out["resolution_y"] = int(size[0]), int(size[1])
    return out


def _submit(db: Session, p, actor: str, channel: str, *, job: m.Job, scene_type: str, opts: dict, stage: str,
            raw: dict, note: Optional[str], draft: Optional[m.RenderJob] = None, spec_override: Optional[dict] = None,
            revision_of: Optional[int] = None, edits: Optional[list] = None) -> m.RenderJob:
    spec = spec_override if spec_override is not None else stage_spec(raw, scene_type, opts, stage)
    from .try_guest import GUEST as _G, shrink_render_payload as _shrink   # v8.71.0: free-try guests get preview size only
    if _G.get():
        spec = _shrink({"spec": spec})["spec"]
    res = _call("POST", "/v1/renders", {"scene_type": scene_type, "spec": spec, "sync": False})
    r = m.RenderJob(company_id=p.company_id, job_id=job.id, stage=stage, draft_id=draft.id if draft else None, scene_type=scene_type,
                    options=opts, spec=spec, note=(note or "").strip()[:300] or None, service_job_id=str(res.get("job_id") or ""),
                    status=str(res.get("status") or "queued"), error=res.get("error"), width=spec.get("resolution_x"),
                    height=spec.get("resolution_y"), created_by_user_id=getattr(p, "user_id", None), created_by=actor[:120], channel=channel,
                    revision_of=revision_of, edits=edits)
    db.add(r)
    db.flush()
    if not r.service_job_id:
        r.status, r.error = "failed", "The render service did not return a job id"
    ops.audit(db, p.company_id, f"render.{stage}", "render", r.id, actor, channel,
              {"job_id": job.id, "scene_type": scene_type, "options": opts, "size": f"{r.width}x{r.height}",
               "service_job_id": r.service_job_id, **({"draft_id": draft.id} if draft else {}),
               **({"revision_of": revision_of, "edits": (edits or [])[:30]} if revision_of else {})})
    return r


def start_draft(db: Session, p, actor: str, channel: str, *, job_id, scene_type: str, options: Optional[dict] = None,
                note: Optional[str] = None) -> dict:
    """Make Draft: the fast low-resolution look for approval. Cheap; run as many as needed."""
    try:
        job = ops.get_job(db, p.company_id, int(job_id))
    except (TypeError, ValueError):
        raise ops.ValidationError("Pick the job first") from None
    from . import tester_feedback
    tester_feedback.check_job_access(db, p, job.id)          # v8.30.0
    tester_feedback.check_cap(db, p, "draft")
    raw = _raw_presets()
    opts = clean_options(raw, scene_type, options)
    spec_override, edits_pref, applied = None, None, None
    try:
        base = stage_spec(raw, scene_type, opts, "draft")
        new_spec, edits_pref, applied = tester_feedback.apply_preferences(db, p, scene_type, base)
        if applied:
            spec_override = new_spec
    except Exception:                                       # noqa: BLE001 - a personal preference never blocks a draft
        spec_override, edits_pref, applied = None, None, None
    r = _submit(db, p, actor, channel, job=job, scene_type=scene_type, opts=opts, stage="draft", raw=raw, note=note,
                spec_override=spec_override, edits=(edits_pref or None) if applied else None)
    tester_feedback.record_usage(db, p, "draft", r.id)
    if applied:
        tester_feedback.log_edit(db, p, instruction="(automatic) " + "; ".join(applied), source="preference", job_id=job.id,
                                 scene_type=scene_type, interpreted="; ".join(edits_pref or []), outcome="kept",
                                 after_render_id=r.id, prefs_applied=applied)
    db.commit()
    return serialize(r, job)


def approve_final(db: Session, p, actor: str, render_id: int, channel: str = "web") -> dict:
    """Approve & make Final: only from a finished draft, once, with the draft's exact options (Mark's rule)."""
    draft = _get_for(db, p, render_id)
    if draft.stage != "draft":
        raise ops.ValidationError("Only a draft can be approved - finals are made from an approved draft")
    if draft.status != "succeeded":
        raise ops.ConflictError("Wait for the draft to finish and look at it before approving the final")
    from . import tester_feedback
    tester_feedback.check_cap(db, p, "final")
    existing = _final_for(db, draft)
    if existing is not None:
        raise ops.ConflictError(f"This draft already has a final (rendering #{existing.id}, {existing.status})")
    raw = _raw_presets()
    edited = draft.edits is not None and bool(draft.spec)
    opts = dict(draft.options or {}) if edited else clean_options(raw, draft.scene_type, draft.options)
    draft.approved_by, draft.approved_at = actor[:120], datetime.now(timezone.utc)
    ops.audit(db, p.company_id, "render.approve", "render", draft.id, actor, channel, {"job_id": draft.job_id})
    r = _submit(db, p, actor, channel, job=draft.job, scene_type=draft.scene_type, opts=opts, stage="final", raw=raw,
                note=draft.note, draft=draft, spec_override=edited_spec(draft.spec, "final") if edited else None,
                edits=draft.edits if edited else None)
    tester_feedback.record_usage(db, p, "final", r.id)
    db.commit()
    return serialize(r, draft.job)


def discard(db: Session, p, actor: str, render_id: int, channel: str = "web", confirm_final: bool = False) -> dict:
    """v8.26.1: Discard an unwanted DRAFT (removes it from the job's list / gallery). A draft that already has a final is kept
    (delete the final first); a FINAL is only deleted with confirm_final (its copy in Job Photos is left alone)."""
    r = _get_for(db, p, render_id)
    if r.stage == "draft":
        fin = _final_for(db, r)
        if fin is not None:
            raise ops.ConflictError(f"This draft already has a final (rendering #{fin.id}) - delete the final first if you really want it gone")
        for f in db.scalars(select(m.RenderJob).options(defer(m.RenderJob.image_bytes)).where(m.RenderJob.draft_id == r.id)):
            db.delete(f)                                         # only failed finals can be here
    elif not confirm_final:
        raise ops.ConflictError("This is a final rendering. Deleting it needs an explicit confirmation (confirm_final=true)")
    info = {"job_id": r.job_id, "stage": r.stage, "scene_type": r.scene_type, "status": r.status, "photo_id": r.photo_id}
    ops.audit(db, p.company_id, "render.discarded" if r.stage == "draft" else "render.deleted", "render", r.id, actor, channel, info)
    db.delete(r)
    db.commit()
    return {"ok": True, "id": render_id, "stage": info["stage"], "job_id": info["job_id"]}


def _save_to_photos(db: Session, r: m.RenderJob) -> None:
    """A finished FINAL goes into the job's files (Job Photos, type Other) so the office finds it with the job."""
    ph = m.JobPhoto(company_id=r.company_id, job_id=r.job_id, uploaded_by_user_id=r.created_by_user_id,
                    uploaded_by_name=(r.created_by or "Rendering")[:120], category="other",
                    caption=f"Rendering - final {r.width}x{r.height}: {SCENE_LABELS.get(r.scene_type, r.scene_type)} (rendering #{r.id})"[:500],
                    photo_bytes=r.image_bytes, photo_mime=r.image_mime or "image/png")
    db.add(ph)
    db.flush()
    r.photo_id = ph.id
    ops.audit(db, r.company_id, "render.saved", "render", r.id, r.created_by, r.channel or "web", {"job_id": r.job_id, "photo_id": ph.id})


def refresh(db: Session, r: m.RenderJob) -> bool:
    """Ask the service about a queued / running render; store the image when it succeeds. True when something changed."""
    if r.status in TERMINAL or not r.service_job_id:
        return False
    try:
        res = _call("GET", f"/v1/renders/{r.service_job_id}")
    except ops.NotFoundError:
        res = {"status": "failed", "error": "The render service lost this render (it may have been redeployed) - make it again"}
    except ops.ServiceError:
        return False                                             # service busy / unreachable: keep waiting, try next poll
    st = str(res.get("status") or r.status)
    if st == r.status and st not in TERMINAL:
        return False
    r.status = st
    if st == "succeeded":
        try:
            data, mime = _call("GET", f"/v1/renders/{r.service_job_id}/image", raw=True)
        except ops.ServiceError:
            r.status = "running"                                 # image not ready to fetch yet: try again next poll
            return False
        r.image_bytes, r.image_mime = data, (mime or "image/png").split(";")[0]
        r.render_seconds = res.get("render_seconds") or res.get("duration_s")
        r.finished_at = datetime.now(timezone.utc)
        ops.audit(db, r.company_id, "render.done", "render", r.id, r.created_by, r.channel or "web",
                  {"job_id": r.job_id, "stage": r.stage, "render_seconds": r.render_seconds})
        if r.stage == "final":
            _save_to_photos(db, r)
    elif st == "failed":
        r.error = str(res.get("error") or "The render failed")[:2000]
        r.finished_at = datetime.now(timezone.utc)
        ops.audit(db, r.company_id, "render.failed", "render", r.id, r.created_by, r.channel or "web",
                  {"job_id": r.job_id, "stage": r.stage, "error": r.error[:300]})
    return True


def _poll_open(db: Session, rows: list[m.RenderJob]) -> None:
    changed = False
    if configured():
        for r in rows:
            if r.status not in TERMINAL:
                changed = refresh(db, r) or changed
    if changed:
        db.commit()


def get_render(db: Session, p, render_id: int) -> dict:
    r = _get_for(db, p, render_id)
    _poll_open(db, [r])
    fin = _final_for(db, r) if r.stage == "draft" else None
    _poll_open(db, [fin] if fin else [])
    return serialize(r, None, serialize(fin) if fin else None, _avg_seconds(db, p.company_id, r.stage))


def list_renders(db: Session, p, job_id: Optional[int] = None, limit: int = 60) -> dict:
    from . import tester_feedback
    q = select(m.RenderJob).options(defer(m.RenderJob.image_bytes)).where(m.RenderJob.company_id == p.company_id)
    tjobs = tester_feedback.tester_job_ids(db, p.company_id)
    if tester_feedback.is_tester(p):
        mine = {j for j in tjobs if tester_feedback._tester_job_owner(db, p.company_id, j) == p.user_id}
        q = q.where(m.RenderJob.job_id.in_(mine or {-1}))
    elif tjobs:
        q = q.where(m.RenderJob.job_id.not_in(tjobs))
    if job_id:
        tester_feedback.check_job_access(db, p, job_id)
        q = q.where(m.RenderJob.job_id == int(job_id))
    rows = list(db.scalars(q.order_by(m.RenderJob.id.desc()).limit(min(limit, 200))))
    _poll_open(db, rows)
    finals = {r.draft_id: r for r in rows if r.stage == "final" and r.status != "failed"}
    avg = {s: _avg_seconds(db, p.company_id, s) for s in STAGES}
    items = [serialize(r, None, serialize(finals[r.id]) if r.id in finals else None, avg[r.stage]) for r in rows]
    return {"configured": configured(), "renders": items, "pending": sum(1 for r in rows if r.status not in TERMINAL)}


def image(db: Session, p, render_id: int) -> tuple[bytes, str, str]:
    r = _get_for(db, p, render_id)
    if r.status != "succeeded" or not r.image_bytes:
        raise ops.ConflictError("This rendering has no picture yet")
    name = f"{(r.job.job_number if r.job else 'job')}-rendering-{r.id}-{r.stage}-{r.width}x{r.height}.png"
    return r.image_bytes, r.image_mime or "image/png", re.sub(r"[^A-Za-z0-9._-]", "_", name)


def activity(db: Session, p, job_id: Optional[int] = None, limit: int = 100) -> list[dict]:
    """Who rendered what and when: the audit log rows for renderings (draft, approve, final, done, failed, saved)."""
    from . import tester_feedback
    tjobs = tester_feedback.tester_job_ids(db, p.company_id)
    mine = ({j for j in tjobs if tester_feedback._tester_job_owner(db, p.company_id, j) == p.user_id}
            if tester_feedback.is_tester(p) else None)
    if job_id:
        tester_feedback.check_job_access(db, p, job_id)
    rows = db.scalars(select(m.AuditLog).where(m.AuditLog.company_id == p.company_id, m.AuditLog.entity_type == "render")
                      .order_by(m.AuditLog.id.desc()).limit(500))
    out = []
    for a in rows:
        d = a.detail or {}
        if mine is not None and d.get("job_id") not in mine:
            continue                                     # v8.30.0: testers only see their own projects' log
        if mine is None and d.get("job_id") in tjobs:
            continue                                     # company logins never see tester projects
        if job_id and d.get("job_id") != int(job_id):
            continue
        out.append({"id": a.id, "at": _iso(a.created_at), "actor": a.actor, "channel": a.channel, "action": a.action,
                    "render_id": a.entity_id, "job_id": d.get("job_id"), "scene_type": d.get("scene_type"),
                    "size": d.get("size"), "render_seconds": d.get("render_seconds"), "error": d.get("error")})
        if len(out) >= limit:
            break
    return out


# Ask AI hook (optional): services/ai_render.py registers request_render_draft / render_options with ai_assistant.


# ----------------------------------------------------------------------------- v8.29.1: plain-language revisions + going back
def submit_revision(db: Session, p, actor: str, channel: str, *, render_id: int, spec: dict, size: Optional[tuple] = None,
                    note: Optional[str] = None, edits: Optional[list] = None) -> dict:
    """A NEW draft from an edited scene (render_edit.plan). The draft it came from is left exactly as it was."""
    src = _get_for(db, p, render_id)
    if src.stage != "draft":
        raise ops.ValidationError("Only a draft can be revised - finals stay as they are")
    from . import tester_feedback
    tester_feedback.check_cap(db, p, "draft")
    r = _submit(db, p, actor, channel, job=src.job, scene_type=src.scene_type, opts=dict(src.options or {}), stage="draft", raw={},
                note=note if note is not None else src.note, spec_override=edited_spec(spec, "draft", size), revision_of=src.id,
                edits=list(edits or []))
    tester_feedback.record_usage(db, p, "revision", r.id)
    db.commit()
    return serialize(r, src.job)


def restore(db: Session, p, actor: str, channel: str, render_id: int) -> dict:
    """Go back to an earlier draft: a NEW draft row with that draft's scene and picture (nothing re-renders, nothing is deleted)."""
    src = _get_for(db, p, render_id)
    if src.stage != "draft":
        raise ops.ValidationError("Pick a draft to go back to")
    if src.status != "succeeded" or not src.image_bytes:
        raise ops.ConflictError("That draft has no finished picture to go back to")
    now = datetime.now(timezone.utc)
    r = m.RenderJob(company_id=src.company_id, job_id=src.job_id, stage="draft", scene_type=src.scene_type, options=dict(src.options or {}),
                    spec=dict(src.spec or {}), note=(f"Back to draft #{src.id}. " + (src.note or ""))[:300], service_job_id=src.service_job_id,
                    status="succeeded", width=src.width, height=src.height, render_seconds=0.0, image_bytes=src.image_bytes,
                    image_mime=src.image_mime, created_by_user_id=getattr(p, "user_id", None), created_by=actor[:120], channel=channel,
                    revision_of=src.id, edits=list(src.edits) if src.edits is not None else None, created_at=now, finished_at=now)
    db.add(r)
    db.flush()
    ops.audit(db, p.company_id, "render.restore", "render", r.id, actor, channel, {"job_id": src.job_id, "restored_from": src.id})
    db.commit()
    return serialize(r, src.job)


PREVIEW = {"quality": "draft", "resolution_x": 640, "resolution_y": 360, "samples": 8, "adaptive_threshold": 0.12}


def preview_submit(scene_type: str, spec: dict) -> dict:
    """A quick low-sample picture of an edit BEFORE Confirm (640x360, 8 samples). Not saved as a draft."""
    _need_key()
    sp = {k: v for k, v in (spec or {}).items() if k not in PREVIEW}
    sp.update(PREVIEW)
    res = _call("POST", "/v1/renders", {"scene_type": scene_type, "spec": sp, "sync": False})
    return {"service_job_id": str(res.get("job_id") or ""), "status": str(res.get("status") or "queued")}


def preview_status(service_job_id: str) -> dict:
    res = _call("GET", f"/v1/renders/{service_job_id}")
    return {"status": str(res.get("status") or "queued"), "error": res.get("error")}


def preview_image(service_job_id: str) -> tuple[bytes, str]:
    data, mime = _call("GET", f"/v1/renders/{service_job_id}/image", raw=True)
    return data, (mime or "image/png").split(";")[0]
