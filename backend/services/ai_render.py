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

RENDER_ROLES = ("owner", "pm", "superintendent", "tester")   # v8.30.0: testers use the Rendering tab edits (route guard limits them to rendering)


def _job(db, cid: int, a: dict, p=None) -> m.Job:
    job = _job_any(db, cid, a)
    if p is not None:                                   # v8.30.0 tester isolation
        from . import tester_feedback
        tester_feedback.check_job_access(db, p, job.id)
    return job


def _job_any(db, cid: int, a: dict) -> m.Job:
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
    job = _job(db, p.company_id, a, p)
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
    job = _job(db, p.company_id, a, p)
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


def _draft_for(db, p, a) -> m.RenderJob:
    if a.get("render_id"):
        r = rendering._get_for(db, p, int(a["render_id"]))
    else:
        job = _job(db, p.company_id, a, p)
        r = db.scalar(select(m.RenderJob).where(m.RenderJob.company_id == p.company_id, m.RenderJob.job_id == job.id,
                                                m.RenderJob.stage == "draft").order_by(m.RenderJob.id.desc()))
        if r is None:
            raise ops.NotFoundError(ai.T("That job has no drafts yet - make one on the Rendering tab first",
                                         "Ese trabajo aún no tiene borradores - haga uno en la pestaña Renderizado primero"))
    if r.stage != "draft":
        raise ops.ValidationError(ai.T("Finals are never changed - pick the draft (a person approves one draft as the final)",
                                       "Los finales no se cambian - elija el borrador (una persona aprueba un borrador como final)"))
    return r


def d_revise_render(db, p, a):
    """v8.29.1: plain-language changes to a draft -> a plain summary; Confirm starts a NEW draft revision."""
    from . import render_edit as re_
    r = _draft_for(db, p, a)
    if r.status in ("queued", "running"):
        raise ops.ConflictError(ai.T("Wait for this draft to finish first", "Espere a que termine este borrador"))
    text = str(a.get("changes") or "").strip()[:1500]
    if not text:
        raise ops.ValidationError(ai.T("Say what to change", "Diga qué cambiar"))
    lang = "es" if str(a.get("lang") or ai.CUR_LANG.get()).lower().startswith("es") else "en"
    pl = re_.plan(r.scene_type, dict(r.spec or {}), text, lang, llm=re_.llm_ops())
    job = r.job
    label = rendering.SCENE_LABELS.get(r.scene_type, rendering._words(r.scene_type))
    title = (f"Revisar el borrador #{r.id} ({label}) del trabajo {job.job_number} - {job.name}" if lang == "es"
             else f"Revise draft #{r.id} ({label}) for job {job.job_number} - {job.name}")
    summary = re_.summary_text(pl, title, lang)
    if not pl["has_changes"]:
        raise ops.ValidationError(summary)
    clean = {"render_id": r.id, "job_id": r.job_id, "scene_type": r.scene_type, "_spec": pl["spec"], "size": list(pl["size"]),
             "edits": (pl["lines"] + pl["rules"])[:40], "note": text[:300], "lang": lang}
    return summary, clean


def x_revise_render(db, p, provider, a):
    return rendering.submit_revision(db, p, ai.actor_name(p, provider), "ai", render_id=int(a["render_id"]), spec=a["_spec"],
                                     size=tuple(a.get("size") or (1280, 720)), note=a.get("note"), edits=a.get("edits"))


def d_restore_draft(db, p, a):
    r = _draft_for(db, p, a)
    if r.status != "succeeded":
        raise ops.ConflictError(ai.T("That draft has no finished picture to go back to", "Ese borrador no tiene imagen terminada"))
    job = r.job
    text = ai.T(f"Go back to draft #{r.id} for job {job.job_number} - {job.name}: a new current draft with that picture and scene. "
                "Nothing is deleted and nothing re-renders.",
                f"Volver al borrador #{r.id} del trabajo {job.job_number} - {job.name}: un borrador actual nuevo con esa imagen y escena. "
                "No se borra nada y no se vuelve a renderizar.")
    return text, {"render_id": r.id, "job_id": r.job_id}


def x_restore_draft(db, p, provider, a):
    return rendering.restore(db, p, ai.actor_name(p, provider), "ai", int(a["render_id"]))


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
    "revise_render": {"perms": ("renders.create",), "confirm": True, "describe": d_revise_render, "execute": x_revise_render,
                      "desc": "Change a DRAFT rendering from plain words, EN or ES, several changes at once: move / turn / remove / add "
                              "objects (umbrella onto the deck, chairs facing the pool, remove string lights, add two chaises), plant "
                              "depth, colors and materials (pool deck travertine, navy umbrella, matte coping), time of day and sky, "
                              "camera / view, layout, palette, roof type and color, any scene option, full resolution. Pass the user's "
                              "words unchanged in changes. The Confirm card lists every change plus Mark's standing render rules; "
                              "Confirm makes a NEW draft (the old one stays, so it can be brought back). Never a final. Requests that "
                              "need a new 3D model or a generator rebuild (thinner banana stalks, a more natural waterfall shape) are "
                              "listed as not possible - Chief of Staff handles those; don't offer to send them anywhere.",
                      "params": _O({"render_id": _I("Draft rendering id (default: the job's latest draft)"),
                                    "job_id": _I("Job id"), "job": _S("Job number or name when the id is not known"),
                                    "changes": _S("The user's change request, word for word"),
                                    "lang": _S("en or es", enum=["en", "es"])}, ["changes"])},
    "restore_render_draft": {"perms": ("renders.create",), "confirm": True, "describe": d_restore_draft, "execute": x_restore_draft,
                             "desc": "Go back (undo) to an earlier DRAFT rendering: makes it the current draft again as a new draft row "
                                     "with the same picture and scene. Nothing is deleted or re-rendered. The user taps Confirm.",
                             "params": _O({"render_id": _I("The earlier draft's rendering id")}, ["render_id"])},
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
