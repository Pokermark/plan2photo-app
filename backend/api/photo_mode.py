"""v8.31.0 Photo mode routes (/v1/photo-mode/...). Registered on the main /v1 router by main.py (register(...)), so they get the
same sign-in, subcontractor / field-only guards and the v8.30.0 tester guard. Same rights as the Rendering tab: renders.view to
look, renders.create to make pictures. NOTE: no 'from __future__ import annotations' here - the route signatures use the
Annotated dependency objects passed in."""
from typing import Annotated, Optional

from fastapi import File, Form, UploadFile
from fastapi.responses import Response
from starlette.concurrency import run_in_threadpool

from ..services import photo_mode as svc


def register(v1, P, DB, ACTOR, need) -> None:
    view, make = need("renders.view"), need("renders.create")
    tags = ["photo mode"]

    @v1.get("/photo-mode/options", tags=tags, dependencies=[view],
            summary="Photo mode: is it connected, the model + license, price per image, modes, color areas and colors")
    def photo_mode_options():
        return svc.options()

    @v1.post("/photo-mode/analyze", tags=tags, dependencies=[view],
             summary="Round 2: read a photo (multipart 'photo') with Grok and suggest the room type and the fixed features that must stay")
    async def photo_mode_analyze(p: P, photo: Annotated[UploadFile, File()]):
        data = await photo.read(svc.MAX_UPLOAD + 1)
        return await run_in_threadpool(svc.analyze, data)

    @v1.get("/photo-mode/edits", tags=tags, dependencies=[view], summary="Photo edits for a job (yours only for a tester), newest first")
    def photo_mode_list(p: P, db: DB, job_id: Optional[int] = None):
        return svc.list_edits(db, p, job_id)

    @v1.post("/photo-mode/edits", tags=tags, dependencies=[make], status_code=201,
             summary="Upload a room / house photo (multipart 'photo') + mode (stage | remodel | exterior), instructions, colors "
                     "(JSON list of {area, name, hex}), room (living room, kitchen...), keep (things that must stay), label (Virtually staged on/off). Returns the queued edit; poll GET /edits/{id}")
    async def photo_mode_create(p: P, db: DB, actor: ACTOR, job_id: Annotated[int, Form()], photo: Annotated[UploadFile, File()],
                                mode: Annotated[str, Form()] = "stage", instructions: Annotated[Optional[str], Form()] = None,
                                colors: Annotated[Optional[str], Form()] = None, label: Annotated[Optional[str], Form()] = None,
                                seed: Annotated[Optional[str], Form()] = None, room: Annotated[Optional[str], Form()] = None,
                                keep: Annotated[Optional[str], Form()] = None,
                                request_id: Annotated[Optional[str], Form()] = None):
        data = await photo.read(svc.MAX_UPLOAD + 1)
        return await run_in_threadpool(svc.start, db, p, actor[0], actor[1], job_id=job_id, photo=data, mode=mode,
                                       instructions=instructions or "", colors=colors, label=label, seed=seed,
                                       room=room or "", keep=keep or "", request_id=request_id)

    @v1.get("/photo-mode/edits/{edit_id}", tags=tags, dependencies=[view], summary="One photo edit (checks RunPod while it runs)")
    def photo_mode_get(edit_id: int, p: P, db: DB):
        return svc.get_edit(db, p, edit_id)

    @v1.post("/photo-mode/edits/{edit_id}/revise", tags=tags, dependencies=[make], status_code=201,
             summary="Edit by typing: {changes} -> a NEW draft made from this finished picture with only that change")
    def photo_mode_revise(edit_id: int, body: dict, p: P, db: DB, actor: ACTOR):
        return svc.revise(db, p, actor[0], actor[1], edit_id, str((body or {}).get("changes") or ""))

    @v1.post("/photo-mode/edits/{edit_id}/full", tags=tags, dependencies=[make], status_code=201,
             summary="Make the full-resolution copy of a finished draft (up to 1536 px on the long side, the photo's own shape)")
    def photo_mode_full(edit_id: int, p: P, db: DB, actor: ACTOR):
        return svc.full_resolution(db, p, actor[0], actor[1], edit_id)

    @v1.patch("/photo-mode/edits/{edit_id}", tags=tags, dependencies=[make], summary="Turn the 'Virtually staged' label on or off {label: true|false}")
    def photo_mode_label(edit_id: int, body: dict, p: P, db: DB, actor: ACTOR):
        return svc.set_label(db, p, actor[0], edit_id, bool((body or {}).get("label")))

    @v1.post("/photo-mode/edits/{edit_id}/save", tags=tags, dependencies=[make], status_code=201,
             summary="Save the finished picture (with its label setting) to the job's photos (category before_after)")
    def photo_mode_save(edit_id: int, p: P, db: DB, actor: ACTOR):
        return svc.save_to_photos(db, p, actor[0], edit_id)

    @v1.delete("/photo-mode/edits/{edit_id}", tags=tags, dependencies=[make], summary="Remove a photo edit from the list")
    def photo_mode_discard(edit_id: int, p: P, db: DB, actor: ACTOR):
        return svc.discard(db, p, actor[0], edit_id)

    @v1.get("/photo-mode/edits/{edit_id}/image", tags=tags, dependencies=[view],
            summary="The picture (JPEG). ?before=1 the uploaded photo; ?label=0/1 override the label; ?download=1 to save it")
    def photo_mode_image(edit_id: int, p: P, db: DB, before: bool = False, download: bool = False, label: Optional[int] = None):
        data, mime, name = svc.image(db, p, edit_id, before=before, labeled=None if label is None else bool(label))
        h = {"Cache-Control": "private, max-age=60"}
        if download:
            h["Content-Disposition"] = f'attachment; filename="{name}"'
        return Response(content=data, media_type=mime, headers=h)
