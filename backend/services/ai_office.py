"""v8.54.0: office-manager tools for Ask AI - job schedules, subcontractor compliance (COIs, W-9s, licenses, lien waivers)
and vendor setup, so the office manager can do these from the chat instead of navigating the screens.

Same rules as ai_ops.py: every change is a PREVIEW card that runs only after the same user taps Confirm; nothing is
deleted; the signed-in user's real permissions are checked on every call; the tools call the same service functions as
the screens (same validations, same audit trail)."""
from __future__ import annotations

from pydantic import ValidationError as PydanticValidationError

from .. import schemas
from . import ai_assistant as ai
from . import ai_ops
from . import compliance as comp
from . import field_ops
from . import operations as ops
from . import payables as pay_svc
from .ai_assistant import T, _INT, _OBJ, _STR, actor_name

_O, _B, _PM, _S = "owner", "bookkeeper", "pm", "superintendent"
_BOOL = lambda d: {"type": "boolean", "description": d}  # noqa: E731


def _who(p, provider) -> str:
    return actor_name(p, provider)


def _card(lines: list[str]) -> str:
    return "\n".join(x for x in lines if x)


def _pyd(model, data: dict) -> dict:
    """Validate with the same pydantic schema the screen's API route uses; a short, readable error on failure."""
    try:
        return model(**data).model_dump(exclude_none=True)
    except PydanticValidationError as e:
        bad = "; ".join(f"{'.'.join(str(x) for x in err.get('loc', ()))}: {err.get('msg')}" for err in e.errors()[:4])
        raise ops.ValidationError(bad or "Invalid values")


_TASK_KEYS = ("title", "csi_division", "assigned_trade", "start_date", "end_date", "status", "percent_complete",
              "is_milestone", "predecessor_id", "notes")


# ============================================================================= schedule
def t_list_schedule(db, p, a):
    j = ai_ops._job(db, p, a)
    out = field_ops.schedule(db, p.company_id, j.id, a.get("as_of") or None)
    tasks = out.get("tasks") or []
    slim = [{k: t.get(k) for k in ("id", "title", "csi_division", "assigned_trade", "start_date", "end_date", "status",
                                   "percent_complete", "is_milestone", "predecessor_id", "is_overdue", "is_blocked") if k in t}
            for t in tasks[:150]]
    return {"job": ai_ops._jl(j), "summary": out.get("summary"), "slip_alerts": (out.get("slip_alerts") or [])[:20], "tasks": slim,
            "truncated": len(tasks) > 150}


def d_add_schedule_task(db, p, a):
    j = ai_ops._job(db, p, a)
    clean = _pyd(schemas.ScheduleTaskCreate, {k: a[k] for k in _TASK_KEYS if a.get(k) not in (None, "")})
    rows = [T(f"Add a schedule {'milestone' if clean.get('is_milestone') else 'task'} to {ai_ops._jl(j)}",
              f"Agregar al cronograma de {ai_ops._jl(j)}"),
            f"{clean['title']}", f"{clean['start_date']} -> {clean.get('end_date') or clean['start_date']}"]
    if clean.get("csi_division"):
        rows.append(f"CSI {clean['csi_division']}")
    if clean.get("assigned_trade"):
        rows.append(T(f"Trade: {clean['assigned_trade']}", f"Oficio: {clean['assigned_trade']}"))
    return _card(rows), {"job_id": j.id, **clean}


def x_add_schedule_task(db, p, provider, a):
    a = dict(a)
    jid = a.pop("job_id")
    return field_ops.create_task(db, p.company_id, int(jid), a, _who(p, provider), "ai")


def d_update_schedule_task(db, p, a):
    try:
        tid = int(a.get("task_id"))
    except (TypeError, ValueError):
        raise ops.ValidationError(T("Which schedule task? (task_id - list_schedule shows the ids)",
                                    "¿Qué tarea? (task_id - list_schedule muestra los números)"))
    t = field_ops.get_task(db, p.company_id, tid)
    ch = {k: a[k] for k in _TASK_KEYS if k in a and a.get(k) not in (None, "")}
    if not ch:
        raise ops.ValidationError(T("Nothing to change", "Nada que cambiar"))
    ch = _pyd(schemas.ScheduleTaskUpdate, ch)
    rows = [T(f"Update schedule task #{t.id} {t.title}", f"Cambiar la tarea #{t.id} {t.title}")]
    rows += [f"{k}: {getattr(t, k, None)} -> {v}" for k, v in ch.items()]
    return _card(rows), {"task_id": t.id, **ch}


def x_update_schedule_task(db, p, provider, a):
    a = dict(a)
    tid = a.pop("task_id")
    return field_ops.update_task(db, p.company_id, int(tid), a, _who(p, provider), "ai")


# ============================================================================= compliance (read)
def t_compliance_status(db, p, a):
    s = comp.summary(db, p.company_id)
    name = (a.get("subcontractor_name") or "").strip() or None
    docs = comp.list_docs(db, p.company_id, name, None)
    attention = [d for d in docs if str(d.get("status") or "") in ("expired", "expiring_soon")]
    matrix = s.get("matrix") or []
    if name:
        matrix = [r for r in matrix if comp.norm(name) in comp.norm(r.get("subcontractor_name") or "")]
    waivers = comp.list_waivers(db, p.company_id, None, "requested", name, None)
    return {"as_of": s.get("as_of"), "kpis": s.get("kpis"),
            "subs_needing_attention": [r for r in matrix if r.get("status") != "compliant"][:50],
            "documents_expired_or_expiring": attention[:50], "pending_lien_waivers": waivers[:50],
            "how_to_cite": "Compliance tab (Accounting > Compliance)",
            "note": "Read only. Uploading a COI / W-9 / license file is done on the Compliance screen."}


# ============================================================================= vendors
_VENDOR_KEYS = ("name", "legal_name", "address1", "address2", "city", "state", "zip", "email", "phone", "is_1099", "box_1099",
                "notes")


def d_create_vendor(db, p, a):
    name = " ".join(str(a.get("name") or "").split())
    if not name:
        raise ops.ValidationError(T("Vendor name is required", "Falta el nombre del proveedor"))
    if pay_svc.vendor_by_name(db, p.company_id, name) is not None:
        raise ops.ValidationError(T(f"Vendor '{name}' already exists", f"El proveedor '{name}' ya existe"))
    clean = {k: a[k] for k in _VENDOR_KEYS if a.get(k) not in (None, "")}
    clean["name"] = name[:200]
    rows = [T(f"Add vendor {name}", f"Agregar proveedor {name}")]
    rows += [f"{k}: {v}" for k, v in clean.items() if k != "name"]
    rows.append(T("Tax ID (TIN) is entered on the Vendors & 1099s screen, not in chat.",
                  "El número fiscal (TIN) se escribe en la pantalla Proveedores y 1099, no en el chat."))
    return _card(rows), clean


def x_create_vendor(db, p, provider, a):
    return pay_svc.create_vendor(db, p.company_id, dict(a), _who(p, provider), "ai")


# ============================================================================= registration
_J = _INT("Job id (or pass job: job number / name)")
_TASK_PARAMS = {"title": _STR("Task name"), "csi_division": _STR("2-digit CSI MasterFormat division, e.g. 03 concrete"),
                "assigned_trade": _STR("Trade / sub doing it"), "start_date": _STR("YYYY-MM-DD"),
                "end_date": _STR("YYYY-MM-DD (default = start)"),
                "status": _STR("not_started, in_progress, completed or delayed"),
                "percent_complete": _INT("0-100"), "is_milestone": _BOOL("Milestone (one day)"),
                "predecessor_id": _INT("Task id that must finish first"), "notes": _STR("Notes")}

ai_ops._reg("list_schedule", ("schedule.view",), "A job's schedule: tasks / milestones with ids, dates, status, % complete, "
            "KPIs and slip alerts (read only). Use the ids with update_schedule_task.",
            _OBJ({"job_id": _J, "job": _STR("Job number or name"), "as_of": _STR("Optional YYYY-MM-DD")}), fn=t_list_schedule,
            roles=(_O, _PM, _S, _B))
ai_ops._reg("add_schedule_task", ("schedule.manage",), "PROPOSE adding a schedule task or milestone to a job (confirm card).",
            _OBJ({"job_id": _J, "job": _STR("Job number or name"), **_TASK_PARAMS}, ["title", "start_date"]),
            d=d_add_schedule_task, x=x_add_schedule_task, roles=(_O, _PM, _S))
ai_ops._reg("update_schedule_task", ("schedule.manage",), "PROPOSE a change to a schedule task: dates, status, % complete, "
            "trade, notes (confirm card). Get task ids from list_schedule.",
            _OBJ({"task_id": _INT("Schedule task id"), **_TASK_PARAMS}, ["task_id"]),
            d=d_update_schedule_task, x=x_update_schedule_task, roles=(_O, _PM, _S))
ai_ops._reg("compliance_status", ("accounting.manage",), "Subcontractor compliance: subs on payment hold, expired / expiring "
            "COIs, W-9s and MS licenses, and pending lien waivers (read only).",
            _OBJ({"subcontractor_name": _STR("Optional sub name filter")}), fn=t_compliance_status, roles=(_O, _B))
ai_ops._reg("create_vendor", ("ap.enter",), "PROPOSE a new vendor record (name, contact, address, 1099 flag, terms). Never ask "
            "for or type a tax ID in chat - that goes on the Vendors & 1099s screen.",
            _OBJ({k: (_BOOL("1099 vendor") if k == "is_1099" else _STR(k.replace("_", " "))) for k in _VENDOR_KEYS}, ["name"]),
            d=d_create_vendor, x=x_create_vendor, roles=(_O, _B))

# task inventory: what is now covered
for _t in ai_ops.TASKS:
    if _t["task"] == "RFIs, submittals, schedule":
        _t.update(task="Schedule tasks and milestones", roles=(_O, _PM, _S), coverage="end to end",
                  how="list_schedule, add_schedule_task, update_schedule_task (confirm)")
    elif _t["task"] == "Lien waivers / compliance documents":
        _t.update(coverage="partial", how="compliance_status (holds, expiring COIs / W-9s / licenses, pending waivers); uploads on screen")
ai_ops.TASKS.append({"area": "job", "task": "RFIs and submittals", "roles": (_O, _S), "coverage": "partial",
                     "how": "search_help explains; open_screen opens them (no assistant writes yet)"})
ai_ops.TASKS.append({"area": "weekly", "task": "Add a vendor", "roles": (_O, _B), "coverage": "end to end",
                     "how": "create_vendor (confirm; tax ID on the Vendors screen)"})
