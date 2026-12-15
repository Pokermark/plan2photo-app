"""Phase 35 (v8.19.0) + Phase 38 (v8.24.0): Ask AI hook for the Rendering tab (the tab itself needs no AI).

render_options       - read only: the scene types, and for one scene EVERY field the render service accepts as structured,
                       validated fields (numbers with units and ranges, choices, colors, which building type a field is for).
request_render_draft - free-form: the assistant passes what the person asked for (sizes, pitch, counts, color words...);
                       render_params.normalize() maps it onto the service's exact fields (nearest preset when only presets
                       exist, clamped to the service's ranges, all of it listed), the service checks it (POST /v1/specs/validate),
                       and the Confirm card shows a plain-language summary. Only after Confirm does a DRAFT start, exactly
                       like Make Draft on the Rendering tab.
There is deliberately no AI tool for the final: the 1920x1080 final only runs when a person taps Approve & make Final
on a finished draft in the Rendering tab (Mark's rule, to save render cost).
"""
from __future__ import annotations

from sqlalchemy import select

from .. import models as m
from . import ai_assistant as ai
from . import operations as ops
from . import render_params as rp
from . import rendering

RENDER_ROLES = ("owner", "pm", "superintendent")


def _job(db, cid: int, a: dict) -> m.Job:
    if a.get("job_id"):
        return ops.get_job(db, cid, int(a["job_id"]))
    text = str(a.get("job") or "").strip().lower()
    if not text:
        raise ops.ValidationError("Which job is the rendering for?")
    jobs = list(db.scalars(select(m.Job).where(m.Job.company_id == cid)))
    hit = [j for j in jobs if text in ((j.job_number or "").lower(), (j.name or "").lower())] or \
          [j for j in jobs if text in (j.name or "").lower() or text in (j.job_number or "").lower()]
    if len(hit) != 1:
        raise ops.ValidationError(f"I couldn't pick one job for '{a.get('job')}' - give the job number")
    return hit[0]


def t_render_options(db, p, a):
    o = rendering.options()
    if not o["ok"]:
        return {"connected": False, "message": o["message"]}
    scenes = o["scenes"]
    if a.get("scene_type"):
        scenes = [s for s in scenes if s["key"] == a["scene_type"]]
        if not scenes:
            raise ops.ValidationError("scene_type must be one of: " + ", ".join(s["key"] for s in o["scenes"]))
    out = {"connected": True, "draft_size": o["stages"]["draft"], "final_size": o["stages"]["final"],
           "scenes": [{"scene_type": s["key"], "label": s["label"],
                       "options": {f["name"]: ([x["value"] for x in f.get("options", [])] if f["kind"] in ("select", "color")
                                               else f"number {f.get('min')}-{f.get('max')}") for f in s["fields"]}} for s in scenes],
           "how_to": "Call again with scene_type for every field with its units, range, choices and the building type it is for. "
                     "Colors can be plain words (sage green, dark bronze) or #RRGGBB. For a metal shop, barn, pole barn, steel "
                     "building or garage use exterior_commercial with building_type metal_shop (any width x length, eave height, "
                     "roof pitch, door counts; WALL color = facade_color, roof panels = roof_color, trim = trim_color)."}
    if a.get("scene_type"):
        out["fields"] = rp.field_catalog(rendering._raw_presets(), a["scene_type"])
    return out


def _validate_remote(raw: dict, scene: str, opts: dict) -> None:
    """Ask the service to check the full spec (cross-field rules such as doors that don't fit) before anyone confirms.
    Older services without POST /v1/specs/validate, or a busy service, don't block: the draft is checked again when it starts."""
    try:
        rendering._call("POST", "/v1/specs/validate", {"scene_type": scene, "spec": rendering.stage_spec(raw, scene, opts, "draft"), "sync": False})
    except ops.ValidationError:
        raise
    except ops.ServiceError:
        return


def _prepare(db, p, a) -> dict:
    job = _job(db, p.company_id, a)
    raw = rendering._raw_presets()
    scene = str(a.get("scene_type") or "")
    norm = rp.normalize(raw, scene, a.get("options") or {})
    opts = rendering.clean_options(raw, scene, norm["options"])
    _validate_remote(raw, scene, opts)
    return {"job": job, "raw": raw, "scene": scene, "opts": opts, "notes": norm["notes"], "dropped": norm["dropped"], "shown": norm["shown"]}


def d_render_draft(db, p, a):
    x = _prepare(db, p, a)
    job, scene, opts = x["job"], x["scene"], x["opts"]
    size = rendering.STAGES["draft"]
    lang = "es" if str(a.get("lang") or "").lower().startswith("es") else "en"
    read = [str(s)[:160] for s in (a.get("read_from_picture") or [])][:20]
    guessed = [str(s)[:160] for s in (a.get("guessed") or [])][:20]
    text = rp.summary(x["raw"], scene, rendering.SCENE_LABELS.get(scene, rendering._words(scene)), opts,
                      job_text=f"{job.job_number} - {job.name}", size=f"{size['resolution_x']}x{size['resolution_y']}",
                      notes=x["notes"], dropped=x["dropped"], read_lines=read, guessed=guessed, lang=lang,
                      shown=x["shown"])
    note = str(a.get("note") or "").strip()
    if a.get("reference_photo_id"):
        note = (f"From reference picture (job photo #{int(a['reference_photo_id'])}). " + note).strip()
    clean = {"job_id": job.id, "scene_type": scene, "options": opts, "note": note[:300]}
    return text, clean


def x_render_draft(db, p, provider, a):
    return rendering.start_draft(db, p, ai.actor_name(p, provider), "ai", job_id=a["job_id"], scene_type=a["scene_type"],
                                 options=a.get("options") or {}, note=a.get("note"))


def d_custom_render(db, p, a):
    """Layer 3 (v8.26.1): a request for something the render service can't build goes to Chief of Staff after Confirm."""
    from . import custom_renders as cr
    job = _job(db, p.company_id, a)
    title = str(a.get("title") or "").strip()[:200]
    if not title:
        raise ops.ValidationError("Say what needs to be rendered (title)")
    params = a.get("parameters") if isinstance(a.get("parameters"), dict) else {}
    cb = [str(x)[:200] for x in (a.get("cannot_build") or [])][:20]
    ids = cr._photos_ok(db, p.company_id, job.id, a.get("reference_photo_ids") or [])
    es = str(a.get("lang") or "").startswith("es")
    lines = [(f"Enviar una solicitud de renderizado personalizado a Chief of Staff para el trabajo {job.job_number} - {job.name}: {title}."
              if es else f"Send a custom render request to Chief of Staff for job {job.job_number} - {job.name}: {title}.")]
    if a.get("view"):
        lines.append(("Vista: " if es else "View: ") + str(a["view"])[:120])
    if cb:
        lines.append(("El servicio no puede construir: " if es else "The render service can't build: ") + "; ".join(cb))
    if params:
        lines.append(("Datos conocidos: " if es else "Known details: ") + "; ".join(f"{str(k).replace('_', ' ')}: {v}" for k, v in params.items())[:900])
    if a.get("notes"):
        lines.append(("Notas: " if es else "Notes: ") + str(a["notes"])[:600])
    if ids:
        lines.append((f"Imágenes adjuntas: fotos del trabajo #" if es else "Attached pictures: job photos #") + ", #".join(str(i) for i in ids))
    lines.append("Estado: solicitado. Chief of Staff lo modela en Blender y la imagen terminada llega a las fotos del trabajo." if es else
                 "Status: requested. Chief of Staff models it in Blender and the finished picture is delivered to this job's photos.")
    clean = {"job_id": job.id, "title": title, "view": str(a.get("view") or "")[:120], "scene_type": a.get("scene_type") or None,
             "parameters": params, "cannot_build": cb, "notes": str(a.get("notes") or "")[:2000], "reference_photo_ids": ids}
    return "\n".join(lines), clean


def x_custom_render(db, p, provider, a):
    from . import custom_renders as cr
    return cr.create(db, p, ai.actor_name(p, provider), "ai", **a)


_O, _I, _S = ai._OBJ, ai._INT, ai._STR
TOOLS = {
    "render_options": {"perms": ("renders.view",), "fn": t_render_options,
                       "desc": "Rendering tab: the scene types (Gulf Coast home exterior, kitchen, bathroom, living room, backyard pool, "
                               "commercial exteriors incl. metal shops, commercial interiors). With scene_type: EVERY field the render "
                               "service accepts for that scene - sizes in feet, roof pitch, floors, units, door counts, piling height, "
                               "colors, materials, time of day, camera - with ranges, choices and defaults. Call before request_render_draft.",
                       "params": _O({"scene_type": _S("Only this scene type (returns its full field list)")})},
    "request_render_draft": {"perms": ("renders.create",), "confirm": True, "describe": d_render_draft, "execute": x_render_draft,
                             "desc": "Start a DRAFT rendering (fast, low resolution) for a job. Put everything the user asked for in "
                                     "options using the field names from render_options (plain words are OK for colors and choices, "
                                     "e.g. 'sage green', '6/12', 'noon'); the app maps them to the service's exact values, picks the "
                                     "nearest preset where only presets exist, and lists every substitution on the Confirm card. The user "
                                     "must tap Confirm. You can never start a final: the user approves the draft on the Rendering tab and "
                                     "that makes the 1920x1080 final.",
                             "params": _O({"job_id": _I("Job id"), "job": _S("Job number or name when the id is not known"),
                                           "scene_type": _S("Scene type from render_options"),
                                           "options": {"type": "object", "description": "Field name -> value, from render_options"},
                                           "note": _S("Short note, e.g. what the client asked for"),
                                           "lang": _S("Language the user is writing in: en or es", enum=["en", "es"]),
                                           "reference_photo_id": _I("Job photo id of an attached sketch / photo / plan page the values came from"),
                                           "read_from_picture": {"type": "array", "items": {"type": "string"},
                                                                 "description": "What was read from the attached picture, one short line each"},
                                           "guessed": {"type": "array", "items": {"type": "string"},
                                                       "description": "Values you had to guess (not stated by the user or the picture)"}},
                                          ["scene_type"])},
    "request_custom_render": {"perms": ("renders.create",), "confirm": True, "describe": d_custom_render, "execute": x_custom_render,
                              "desc": "ONLY when the render service truly can't build what the user wants (a one-off feature or "
                                      "custom geometry that no render_options field expresses) AND the user said yes to sending it to "
                                      "Chief of Staff: create a custom render request on the job with a full brief (what, view, every "
                                      "known parameter, what the service can't build, notes, attached picture ids). The user taps "
                                      "Confirm. Chief of Staff models it and the picture is delivered to the job's photos.",
                              "params": _O({"job_id": _I("Job id"), "job": _S("Job number or name when the id is not known"),
                                            "title": _S("What to render, one line"), "view": _S("Which view / camera"),
                                            "scene_type": _S("Closest service scene type, if any"),
                                            "parameters": {"type": "object", "description": "Every known detail: sizes, pitch, colors, materials..."},
                                            "cannot_build": {"type": "array", "items": {"type": "string"},
                                                             "description": "The features the render service can't build"},
                                            "notes": _S("Anything else the user said"),
                                            "reference_photo_ids": {"type": "array", "items": {"type": "integer"},
                                                                    "description": "Job photo ids of attached sketches / photos"},
                                            "lang": _S("en or es", enum=["en", "es"])}, ["title"])},
}

for _name, _spec in TOOLS.items():
    ai.register_tool(_name, _spec, roles=RENDER_ROLES)
