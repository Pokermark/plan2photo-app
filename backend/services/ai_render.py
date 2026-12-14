"""Phase 35 (v8.19.0): optional Ask AI hook for the Rendering tab (the tab itself needs no AI).

render_options   - read only: the scene types and choices the render service accepts.
request_render_draft - waits for the user's Confirm, then starts a DRAFT exactly like Make Draft on the Rendering tab.
There is deliberately no AI tool for the final: the 1920x1080 final only runs when a person taps Approve & make Final
on a finished draft in the Rendering tab (Mark's rule, to save render cost).
"""
from __future__ import annotations

from sqlalchemy import select

from .. import models as m
from . import ai_assistant as ai
from . import operations as ops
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
    return {"connected": True, "draft_size": o["stages"]["draft"], "final_size": o["stages"]["final"], "not_supported": o["not_supported"],
            "scenes": [{"scene_type": s["key"], "label": s["label"],
                        "options": {f["name"]: ([x["value"] for x in f.get("options", [])] if f["kind"] in ("select", "color")
                                                else f"number {f.get('min')}-{f.get('max')}") for f in s["fields"]}} for s in scenes]}


def d_render_draft(db, p, a):
    job = _job(db, p.company_id, a)
    raw = rendering._raw_presets()
    scene = str(a.get("scene_type") or "")
    opts = rendering.clean_options(raw, scene, a.get("options") or {})
    shown = ", ".join(f"{rendering._words(k)}: {rendering._opt_label(v, {})}" for k, v in opts.items()) or "the service's standard choices"
    size = rendering.STAGES["draft"]
    clean = {"job_id": job.id, "scene_type": scene, "options": opts, "note": str(a.get("note") or "")[:300]}
    return (f"Draft rendering ({size['resolution_x']}x{size['resolution_y']}, fast) of {rendering.SCENE_LABELS.get(scene, scene)} for job "
            f"{job.job_number} - {job.name}, with {shown}. Nothing renders until you tap Confirm. The Full HD final only runs after "
            "someone looks at the draft and taps Approve & make Final on the Rendering tab.", clean)


def x_render_draft(db, p, provider, a):
    return rendering.start_draft(db, p, ai.actor_name(p, provider), "ai", job_id=a["job_id"], scene_type=a["scene_type"],
                                 options=a.get("options") or {}, note=a.get("note"))


_O, _I, _S = ai._OBJ, ai._INT, ai._STR
TOOLS = {
    "render_options": {"perms": ("renders.view",), "fn": t_render_options,
                       "desc": "Rendering tab: the scene types (exterior Gulf Coast home, kitchen, bathroom, living room) and the "
                               "choices the render service accepts for each. Call before request_render_draft.",
                       "params": _O({"scene_type": _S("Only this scene type")})},
    "request_render_draft": {"perms": ("renders.create",), "confirm": True, "describe": d_render_draft, "execute": x_render_draft,
                             "desc": "Start a DRAFT rendering (fast, low resolution) for a job on the Rendering tab, using choices "
                                     "from render_options. The user must tap Confirm. You can never start a final: the user "
                                     "approves the draft on the Rendering tab and that makes the 1920x1080 final.",
                             "params": _O({"job_id": _I("Job id"), "job": _S("Job number or name when the id is not known"),
                                           "scene_type": _S("Scene type from render_options"),
                                           "options": {"type": "object", "description": "Option name -> value, from render_options"},
                                           "note": _S("Short note, e.g. what the client asked for")}, ["scene_type"])},
}

for _name, _spec in TOOLS.items():
    ai.register_tool(_name, _spec, roles=RENDER_ROLES)
