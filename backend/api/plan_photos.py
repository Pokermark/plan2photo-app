"""v8.39.0 Plan from photos routes (/v1/plan-photos/...). Registered on the main /v1 router by main.py, so they get the same
sign-in, subcontractor / field-only guards and the tester guard. renders.view to look, renders.create to make a plan.
NOTE: no 'from __future__ import annotations' here - the route signatures use the Annotated dependency objects passed in."""
from typing import Annotated, List, Optional

from fastapi import File, Form, UploadFile
from fastapi.responses import Response
from starlette.concurrency import run_in_threadpool

from ..services import plan_photos as svc


def register(v1, P, DB, ACTOR, need) -> None:
    view, make = need("renders.view"), need("renders.create")
    tags = ["plan from photos"]

    @v1.get("/plan-photos/options", tags=tags, dependencies=[view], summary="Plan from photos: is Grok connected, limits, disclaimer")
    def plan_photos_options():
        return svc.options()

    @v1.get("/plan-photos", tags=tags, dependencies=[view], summary="Plans for a job (yours only for a tester), newest first")
    def plan_photos_list(p: P, db: DB, job_id: Optional[int] = None):
        return svc.list_plans(db, p, job_id)

    @v1.post("/plan-photos", tags=tags, dependencies=[make], status_code=201,
             summary="Upload 1-12 photos (multipart 'photos'), optional 'sketch' and 'measurements' (e.g. 'living room 14x18, "
                     "ceiling 9 ft'); Grok reads them into a plan JSON. Counts as one render toward a tester's monthly cap.")
    async def plan_photos_create(p: P, db: DB, actor: ACTOR, job_id: Annotated[int, Form()],
                                 photos: Annotated[Optional[List[UploadFile]], File()] = None,
                                 sketch: Annotated[Optional[UploadFile], File()] = None,
                                 measurements: Annotated[Optional[str], Form()] = None, name: Annotated[Optional[str], Form()] = None):
        files = []
        for f in (photos or [])[: svc.MAX_PHOTOS + 1]:
            files.append((f.filename or "photo", await f.read(svc.MAX_UPLOAD + 1)))
        sk = None
        if sketch is not None and sketch.filename:
            sk = (sketch.filename, await sketch.read(svc.MAX_UPLOAD + 1))
        return await run_in_threadpool(svc.create, db, p, actor[0], actor[1], job_id=job_id, photos=files, sketch=sk,
                                       measurements=measurements or "", name=name or "")

    @v1.get("/plan-photos/{plan_id}", tags=tags, dependencies=[view], summary="One plan with its full plan JSON")
    def plan_photos_get(plan_id: int, p: P, db: DB):
        return svc.get_plan(db, p, plan_id)

    @v1.patch("/plan-photos/{plan_id}", tags=tags, dependencies=[make],
              summary="Correct rooms {rooms: [{id, name?, width?, depth?, ceiling_ft?, delete?}], name?} and redraw")
    def plan_photos_edit(plan_id: int, body: dict, p: P, db: DB, actor: ACTOR):
        return svc.edit(db, p, actor[0], plan_id, body)

    @v1.delete("/plan-photos/{plan_id}", tags=tags, dependencies=[make], summary="Remove a plan from the list")
    def plan_photos_discard(plan_id: int, p: P, db: DB, actor: ACTOR):
        return svc.discard(db, p, actor[0], plan_id)

    @v1.get("/plan-photos/{plan_id}/plan.{fmt}", tags=tags, dependencies=[view], summary="The drawing: plan.svg or plan.png (?download=1)")
    def plan_photos_drawing(plan_id: int, fmt: str, p: P, db: DB, download: bool = False):
        if fmt not in ("svg", "png"):
            fmt = "png"
        data, mime, fname = svc.drawing(db, p, plan_id, fmt)
        h = {"Cache-Control": "private, no-cache"}
        if download:
            h["Content-Disposition"] = f'attachment; filename="{fname}"'
        return Response(content=data, media_type=mime, headers=h)

    @v1.get("/plan-photos/{plan_id}/render-spec", tags=tags, dependencies=[view],
            summary="Render this plan: the 3D render scene + fields for one room (?room=r1) or the house exterior (no room)")
    def plan_photos_render_spec(plan_id: int, p: P, db: DB, room: Optional[str] = None):
        return svc.spec_for(db, p, plan_id, room)

    @v1.get("/plan-photos/{plan_id}/export.json", tags=tags, dependencies=[view],
            summary="The plan JSON plus Arch Render Plugin render requests (scene_type + spec) for each room it can render and the exterior")
    def plan_photos_export(plan_id: int, p: P, db: DB):
        return svc.export_for(db, p, plan_id)
