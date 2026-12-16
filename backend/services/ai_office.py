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



# ============================================================================= v8.55.0: more office-manager tools
from . import ai_books, ar_payments, closeout  # noqa: E402

_ALL5 = ("owner", "pm", "bookkeeper", "superintendent", "field")


def _usd(v) -> str:
    return ar_payments.usd(v)


# ---- customer payments / deposits (partial allowed)
def d_record_customer_payment(db, p, a):
    pv = ar_payments.preview(db, p.company_id, a.get("invoice_id"), a)
    inv = pv["invoice"]
    j = db.get(ai_ops.m.Job, inv.job_id)
    full = pv["balance_after"] <= 0
    rows = [T(f"Record a {'final' if full else 'PARTIAL'} payment on invoice {pv['label']} (draw #{inv.draw_number}, "
              f"{ai_ops._jl(j) if j else inv.job_id})",
              f"Registrar un pago {'final' if full else 'PARCIAL'} de la factura {pv['label']}"),
            T(f"Invoice net (after retention): {_usd(pv['net'])}", f"Neto de la factura: {_usd(pv['net'])}"),
            T(f"Already received: {_usd(pv['paid_before'])}", f"Ya recibido: {_usd(pv['paid_before'])}"),
            T(f"This payment: {_usd(pv['amount'])} by {pv['method']}" + (f" #{pv['reference']}" if pv['reference'] else "")
              + f" on {pv['received_date'].isoformat()}",
              f"Este pago: {_usd(pv['amount'])} ({pv['method']}) el {pv['received_date'].isoformat()}"),
            T(f"Deposit to: {pv['deposit_account']} {pv['deposit_account_name']}", f"Depositar en: {pv['deposit_account']}"),
            T(f"Balance after: {_usd(pv['balance_after'])}" + (" - invoice will be marked PAID" if full else ""),
              f"Saldo después: {_usd(pv['balance_after'])}" + (" - la factura quedará PAGADA" if full else "")),
            T("Posts to the GL: Dr cash, Cr Accounts Receivable.", "Se registra en el mayor: Db caja, Cr cuentas por cobrar.")]
    clean = {"invoice_id": inv.id, "amount": str(pv["amount"]), "received_date": pv["received_date"].isoformat(),
             "method": pv["method"], "reference": pv["reference"], "deposit_account": pv["deposit_account"], "notes": pv["notes"]}
    return _card(rows), clean


def x_record_customer_payment(db, p, provider, a):
    a = dict(a)
    iid = a.pop("invoice_id")
    return ar_payments.record(db, p.company_id, int(iid), a, _who(p, provider), "ai")


def t_list_invoice_payments(db, p, a):
    inv = ai_ops.acct.get_invoice(db, p.company_id, int(a.get("invoice_id")))
    pays = ar_payments.payments_for(db, p.company_id, inv.id)
    paid = ar_payments.paid_total(db, p.company_id, inv.id)
    return {"invoice_id": inv.id, "invoice_number": inv.invoice_number, "status": inv.status,
            "net_amount": float(inv.net_amount or 0), "paid_to_date": float(paid),
            "balance_due": float(ar_payments._d(inv.net_amount) - paid), "payments": [ar_payments.serialize(x) for x in pays]}


# ---- bills / receipts read from photos (the AI review list)
def _row_brief(d) -> dict:
    f = dict(d.fields or {})
    return {"row_id": d.id, "file": d.file_name, "kind": "bill" if (f.get("kind") == "bill" or f.get("payment_method") == "vendor_account")
            else "receipt", "vendor": f.get("vendor"), "date": f.get("date"), "total": f.get("total"), "job_id": f.get("job_id"),
            "csi_code": f.get("csi_code"), "invoice_number": f.get("invoice_number"), "due_date": f.get("due_date"),
            "flags": [x.get("message") or x.get("level") for x in (d.flags or [])][:6]}


def t_list_bill_review_rows(db, p, a):
    out = ai_books.list_docs(db, p, "review")
    rows = out.get("rows") or out.get("documents") or out.get("items") or []
    return {"rows": rows[:60], "note": "Use post_reviewed_bills with the row ids after the user checks them. "
                                       "Fix a wrong field on the review list first (vendor, job, CSI, amounts)."}


def d_post_reviewed_bills(db, p, a):
    ids = a.get("row_ids") or []
    if isinstance(ids, (int, str)):
        ids = [ids]
    try:
        ids = sorted({int(x) for x in ids})
    except (TypeError, ValueError):
        raise ai_ops.ops.ValidationError("row_ids must be review-row numbers")
    if not ids:
        raise ai_ops.ops.ValidationError(T("Which review rows? (row_ids - list_bill_review_rows shows them)",
                                           "¿Qué filas? (row_ids)"))
    rows, total, problems = [], 0.0, []
    for i in ids:
        d = ai_books.get_doc(db, p, i)
        if d.status != "review":
            raise ai_ops.ops.ConflictError(f"Row #{d.id} was already {d.status}")
        b = _row_brief(d)
        miss = [k for k in ("vendor", "date", "total", "job_id") if b.get(k) in (None, "")]
        if miss:
            problems.append(f"Row #{d.id} needs: {', '.join(miss)}")
        try:
            total += float(b.get("total") or 0)
        except (TypeError, ValueError):
            problems.append(f"Row #{d.id}: total isn't a number")
        rows.append(f"#{d.id} {b['kind']}: {b.get('vendor')} {b.get('date')} {_usd(b.get('total'))} job {b.get('job_id')} "
                    f"CSI {b.get('csi_code') or '-'}" + (f" inv {b['invoice_number']}" if b.get("invoice_number") else "")
                    + (f" [{'; '.join(str(x) for x in b['flags'])}]" if b["flags"] else ""))
    if problems:
        raise ai_ops.ops.ValidationError("; ".join(problems) + " - fix these on the review list first")
    approve = p.can("receipts.approve")
    head = T(f"Post {len(ids)} reviewed row(s), total {_usd(total)}", f"Registrar {len(ids)} fila(s), total {_usd(total)}")
    tail = T("They post to job cost / AP / GL right away." if approve else "They go to the approval queue.",
             "Se registran de inmediato." if approve else "Van a la cola de aprobación.")
    return _card([head] + rows + [tail]), {"row_ids": ids}


def x_post_reviewed_bills(db, p, provider, a):
    return ai_books.post_documents(db, p, [int(x) for x in a.get("row_ids") or []])


# ---- compliance: lien waivers and documents
def d_request_lien_waiver(db, p, a):
    data = {k: a[k] for k in ("job_id", "subcontract_id", "draw_id", "subcontractor_name", "waiver_type", "through_date",
                              "amount", "notes") if a.get(k) not in (None, "")}
    data["status"] = "requested"
    clean = _pyd(schemas.LienWaiverCreate, data)
    if not (clean.get("job_id") or clean.get("draw_id") or clean.get("subcontract_id")):
        raise ai_ops.ops.ValidationError(T("Which job, subcontract or sub pay app is the waiver for?", "¿Para qué obra o pago?"))
    rows = [T(f"Request a {clean.get('waiver_type', 'conditional_progress').replace('_', ' ')} lien waiver",
              f"Solicitar una renuncia de gravamen ({clean.get('waiver_type', 'conditional_progress')})"),
            f"{clean.get('subcontractor_name') or '-'}" + (f" - {_usd(clean['amount'])}" if clean.get("amount") else "")
            + (f" through {clean['through_date']}" if clean.get("through_date") else "")]
    return _card(rows), clean


def x_request_lien_waiver(db, p, provider, a):
    return comp.serialize_waiver(comp.create_waiver(db, p.company_id, dict(a), _who(p, provider), "ai"))


def d_log_compliance_doc(db, p, a):
    data = {k: a[k] for k in ("subcontractor_name", "doc_type", "policy_number", "carrier_name", "coverage_amount",
                              "effective_date", "expiration_date", "notes") if a.get(k) not in (None, "")}
    clean = _pyd(schemas.ComplianceDocCreate, data)
    clean["verified"] = bool(a.get("verified", True))
    rows = [T(f"Log {clean['doc_type']} for {clean['subcontractor_name']}", f"Registrar {clean['doc_type']} de {clean['subcontractor_name']}")]
    rows += [f"{k}: {v}" for k, v in clean.items() if k not in ("subcontractor_name", "doc_type")]
    rows.append(T("The file itself is attached on the Compliance screen.", "El archivo se adjunta en la pantalla de Cumplimiento."))
    return _card(rows), clean


def x_log_compliance_doc(db, p, provider, a):
    d = comp.create_doc(db, p.company_id, dict(a), _who(p, provider), "ai")
    return comp.serialize_doc(d, comp.get_settings(db, p.company_id).expiring_warning_days)


# ---- RFIs, submittals, punch items (generic create / update)
def _mk_closeout(kind, create_schema, update_schema, getter, creator, updater, label_attr, punch=False):
    def d_create(db, p, a):
        j = ai_ops._job(db, p, a)
        clean = _pyd(create_schema, {k: v for k, v in a.items() if k not in ("job_id", "job") and v not in (None, "")})
        first = clean.get("subject") or clean.get("title") or clean.get("description") or ""
        rows = [T(f"New {kind} on {ai_ops._jl(j)}: {first[:120]}", f"Nuevo {kind} en {ai_ops._jl(j)}: {first[:120]}")]
        rows += [f"{k}: {str(v)[:160]}" for k, v in clean.items() if k not in ("subject", "title", "description")]
        return _card(rows), {"job_id": j.id, **clean}

    def x_create(db, p, provider, a):
        a = dict(a)
        jid = int(a.pop("job_id"))
        if punch:
            return creator(db, p.company_id, jid, a, p.can("punch.manage"), _who(p, provider), "ai")
        return creator(db, p.company_id, jid, a, _who(p, provider), "ai")

    def d_update(db, p, a):
        try:
            rid = int(a.get("id"))
        except (TypeError, ValueError):
            raise ai_ops.ops.ValidationError(T(f"Which {kind}? (id)", f"¿Qué {kind}? (id)"))
        rec = getter(db, p.company_id, rid)
        ch = {k: v for k, v in a.items() if k != "id" and v not in (None, "")}
        if not ch:
            raise ai_ops.ops.ValidationError(T("Nothing to change", "Nada que cambiar"))
        ch = _pyd(update_schema, ch)
        rows = [T(f"Update {kind} {getattr(rec, label_attr, rid)}", f"Cambiar {kind} {getattr(rec, label_attr, rid)}")]
        rows += [f"{k}: {str(getattr(rec, k, ''))[:80]} -> {str(v)[:160]}" for k, v in ch.items()]
        return _card(rows), {"id": rec.id, **ch}

    def x_update(db, p, provider, a):
        a = dict(a)
        rid = int(a.pop("id"))
        if punch:
            return updater(db, p.company_id, rid, a, p.can("punch.manage"), _who(p, provider), "ai")
        return updater(db, p.company_id, rid, a, _who(p, provider), "ai")
    return d_create, x_create, d_update, x_update


def _params_from(schema, required=()):
    props = {}
    for name, f in schema.model_fields.items():
        ann = str(f.annotation)
        if "bool" in ann:
            props[name] = _BOOL(f.description or name.replace("_", " "))
        elif "int" in ann and "Literal" not in ann:
            props[name] = _INT(f.description or name.replace("_", " "))
        elif "float" in ann:
            props[name] = {"type": "number", "description": f.description or name.replace("_", " ")}
        else:
            props[name] = _STR(f.description or name.replace("_", " "))
    return props


_CO = [("rfi", "RFI", schemas.RfiCreate, schemas.RfiUpdate, closeout.get_rfi, closeout.create_rfi, closeout.update_rfi,
        "rfi_number", ("rfis.manage",), ["subject", "question"], False),
       ("submittal", "submittal", schemas.SubmittalCreate, schemas.SubmittalUpdate, closeout.get_submittal,
        closeout.create_submittal, closeout.update_submittal, "submittal_number", ("submittals.manage",), ["title"], False),
       ("punch_item", "punch item", schemas.PunchItemCreate, schemas.PunchItemUpdate, closeout.get_punch, closeout.create_punch,
        closeout.update_punch, "item_number", ("punch.write",), ["description"], True)]
for _key, _kind, _cs, _us, _get, _cr, _up, _lab, _perm, _req, _punch in _CO:
    _dc, _xc, _du, _xu = _mk_closeout(_kind, _cs, _us, _get, _cr, _up, _lab, punch=_punch)
    ai_ops._reg(f"create_{_key}", _perm, f"PROPOSE a new {_kind} on a job (confirm card; auto-numbered).",
                _OBJ({"job_id": _J, "job": _STR("Job number or name"), **_params_from(_cs)}, _req), d=_dc, x=_xc, roles=_ALL5)
    ai_ops._reg(f"update_{_key}", _perm, f"PROPOSE a change to a {_kind}: status, dates, answer / response, assignee "
                f"(confirm card).", _OBJ({"id": _INT(f"{_kind} id"), **_params_from(_us)}, ["id"]), d=_du, x=_xu, roles=_ALL5)

_INV_PERMS = tuple(ai.TOOLS["set_invoice_status"]["perms"])
ai_ops._reg("record_customer_payment", _INV_PERMS, "PROPOSE recording a customer payment or deposit on a sent progress "
            "invoice - partial payments allowed (summary card with net, received to date, this payment, balance after; "
            "posts Dr cash / Cr AR after Confirm; marks the invoice paid when the balance reaches $0).",
            _OBJ({"invoice_id": _INT("Customer invoice id (list_invoices)"), "amount": {"type": "number", "description": "Amount received"},
                  "received_date": _STR("YYYY-MM-DD (default today)"), "method": _STR("check, ach, wire, card, cash or other"),
                  "reference": _STR("Check number / transaction id"), "deposit_account": _INT("Cash account number (default 1000)"),
                  "notes": _STR("Notes")}, ["invoice_id", "amount"]),
            d=d_record_customer_payment, x=x_record_customer_payment, roles=(_O, _B))
ai_ops._reg("list_invoice_payments", _INV_PERMS, "Payments received on a customer invoice, paid to date and balance due (read only).",
            _OBJ({"invoice_id": _INT("Customer invoice id")}, ["invoice_id"]), fn=t_list_invoice_payments, roles=(_O, _B))
ai_ops._reg("list_bill_review_rows", ("receipts.submit",), "Bills / receipts the reader pulled from photos or PDFs that are "
            "waiting on the review list (vendor, date, total, job, CSI, duplicate flags) - read only.",
            _OBJ({}), fn=t_list_bill_review_rows, roles=(_O, _B, _PM, _S))
ai_ops._reg("post_reviewed_bills", ("receipts.submit",), "PROPOSE posting checked rows from the bill / receipt review list "
            "(confirm card lists each row and the total). Rows missing vendor / date / total / job are refused.",
            _OBJ({"row_ids": {"type": "array", "items": {"type": "integer"}, "description": "Review row ids"}}, ["row_ids"]),
            d=d_post_reviewed_bills, x=x_post_reviewed_bills, roles=(_O, _B, _PM, _S))
ai_ops._reg("request_lien_waiver", ("accounting.manage",), "PROPOSE requesting a lien waiver from a sub for a job / subcontract / "
            "sub pay app (conditional or unconditional, progress or final) - confirm card.",
            _OBJ({"job_id": _J, "subcontract_id": _INT("Subcontract id"), "draw_id": _INT("Sub pay app id"),
                  "subcontractor_name": _STR("Sub name"), "waiver_type": _STR("conditional_progress, unconditional_progress, "
                                                                              "conditional_final or unconditional_final"),
                  "through_date": _STR("YYYY-MM-DD"), "amount": {"type": "number", "description": "Amount"},
                  "notes": _STR("Notes")}), d=d_request_lien_waiver, x=x_request_lien_waiver, roles=(_O, _B))
ai_ops._reg("log_compliance_doc", ("accounting.manage",), "PROPOSE logging a sub's compliance document record (COI, W-9, "
            "MS license) with policy, carrier, coverage and dates - confirm card. The file is attached on screen.",
            _OBJ(_params_from(schemas.ComplianceDocCreate), ["subcontractor_name", "doc_type"]),
            d=d_log_compliance_doc, x=x_log_compliance_doc, roles=(_O, _B))

for _t in ai_ops.TASKS:
    if _t["task"] == "RFIs and submittals":
        _t.update(coverage="end to end", how="create_rfi / update_rfi, create_submittal / update_submittal (confirm)")
    elif _t["task"] == "Punch list items":
        _t.update(coverage="end to end", how="create_punch_item / update_punch_item (confirm); photos on the screen")
    elif _t["task"] == "Lien waivers / compliance documents":
        _t.update(coverage="end to end", how="compliance_status, request_lien_waiver, log_compliance_doc (confirm); files on screen")
    elif _t["task"] == "Read receipt / bill photos or PDFs":
        _t.update(coverage="end to end", how="Read receipts & bills, then list_bill_review_rows + post_reviewed_bills (confirm)")
ai_ops.TASKS.append({"area": "weekly", "task": "Record customer payments / deposits (partial too)", "roles": (_O, _B),
                     "coverage": "end to end", "how": "record_customer_payment (summary + confirm), list_invoice_payments"})



# ============================================================================= v8.56.0: bids + pay-rate changes
from datetime import date as _date  # noqa: E402

from . import bids as bids_svc  # noqa: E402
from . import payroll as pr_svc  # noqa: E402


def t_list_bids(db, p, a):
    out = bids_svc.list_bids(db, p.company_id, a.get("outcome") or None)
    return {**out, "how_to_cite": "Bids tab"}


def _bid_rows(clean: dict) -> list[str]:
    return [f"{k}: {v}" for k, v in clean.items() if k not in ("project_name", "invites")]


def d_create_bid(db, p, a):
    clean = {k: a[k] for k in ("project_name", "owner_gc", "project_type", "location", "due_at", "estimate_id", "amount", "notes")
             if a.get(k) not in (None, "")}
    if not clean.get("project_name"):
        raise ai_ops.ops.ValidationError(T("Project name is required", "Falta el nombre del proyecto"))
    due = bids_svc._due(clean.get("due_at"))
    clean["due_at"] = due.astimezone(bids_svc.LOCAL).isoformat(timespec="minutes")
    subs = [str(x).strip() for x in (a.get("invite_subs") or []) if str(x).strip()]
    if subs:
        clean["invites"] = [{"sub_name": x} for x in subs]
    rows = [T(f"New bid: {clean['project_name']}", f"Nueva propuesta: {clean['project_name']}"),
            T(f"Due {due.astimezone(bids_svc.LOCAL).strftime('%a %b %d %Y %I:%M %p')} CT", f"Vence {clean['due_at']}")]
    rows += _bid_rows({k: v for k, v in clean.items() if k != "due_at"})
    if subs:
        rows.append(T(f"Invite: {', '.join(subs)}", f"Invitar: {', '.join(subs)}"))
    return _card(rows), clean


def x_create_bid(db, p, provider, a):
    return bids_svc.create_bid(db, p.company_id, dict(a), _who(p, provider), "ai")


def d_update_bid(db, p, a):
    b = bids_svc.get_bid(db, p.company_id, int(a.get("bid_id")))
    ch = {k: a[k] for k in ("project_name", "owner_gc", "project_type", "location", "due_at", "estimate_id", "amount",
                            "outcome", "outcome_note", "notes") if a.get(k) not in (None, "")}
    if not ch:
        raise ai_ops.ops.ValidationError(T("Nothing to change", "Nada que cambiar"))
    if ch.get("outcome") and ch["outcome"] not in bids_svc.OUTCOMES:
        raise ai_ops.ops.ValidationError("outcome must be pending, won, lost or no_bid")
    rows = [T(f"Update bid #{b.id} {b.project_name}", f"Cambiar la propuesta #{b.id} {b.project_name}")]
    rows += [f"{k}: {getattr(b, k, '')} -> {v}" for k, v in ch.items()]
    if ch.get("outcome") == "won" and not b.job_id:
        rows.append(T("Next: convert_bid_to_job can turn it into a job.", "Luego: convert_bid_to_job la convierte en obra."))
    return _card(rows), {"bid_id": b.id, **ch}


def x_update_bid(db, p, provider, a):
    a = dict(a)
    return bids_svc.update_bid(db, p.company_id, int(a.pop("bid_id")), a, _who(p, provider), "ai")


def d_add_bid_invite(db, p, a):
    b = bids_svc.get_bid(db, p.company_id, int(a.get("bid_id")))
    clean = {k: a[k] for k in ("sub_name", "csi_division", "contact", "status", "quote_amount", "notes") if a.get(k) not in (None, "")}
    if not clean.get("sub_name"):
        raise ai_ops.ops.ValidationError(T("Which sub?", "¿Qué subcontratista?"))
    return _card([T(f"Invite {clean['sub_name']} to bid #{b.id} {b.project_name}", f"Invitar a {clean['sub_name']}")]
                 + [f"{k}: {v}" for k, v in clean.items() if k != "sub_name"]), {"bid_id": b.id, **clean}


def x_add_bid_invite(db, p, provider, a):
    a = dict(a)
    return bids_svc.add_invite(db, p.company_id, int(a.pop("bid_id")), a, _who(p, provider), "ai")


def d_update_bid_invite(db, p, a):
    i = bids_svc.get_invite(db, p.company_id, int(a.get("invite_id")))
    ch = {k: a[k] for k in ("status", "quote_amount", "contact", "notes", "csi_division") if a.get(k) not in (None, "")}
    if not ch:
        raise ai_ops.ops.ValidationError(T("Nothing to change", "Nada que cambiar"))
    if ch.get("status") and ch["status"] not in bids_svc.INVITE_STATUSES:
        raise ai_ops.ops.ValidationError("status must be invited, bidding, declined or quote_received")
    if ch.get("status") == "quote_received" and ch.get("quote_amount") is None and i.quote_amount is None:
        raise ai_ops.ops.ValidationError(T("What was the quote amount?", "¿Cuál fue el monto de la cotización?"))
    return _card([T(f"Update {i.sub_name} on bid #{i.bid_id}", f"Cambiar {i.sub_name} en la propuesta #{i.bid_id}")]
                 + [f"{k}: {getattr(i, k, '')} -> {v}" for k, v in ch.items()]), {"invite_id": i.id, **ch}


def x_update_bid_invite(db, p, provider, a):
    a = dict(a)
    return bids_svc.update_invite(db, p.company_id, int(a.pop("invite_id")), a, _who(p, provider), "ai")


def d_convert_bid_to_job(db, p, a):
    b = bids_svc.get_bid(db, p.company_id, int(a.get("bid_id")))
    if b.outcome != "won":
        raise ai_ops.ops.ValidationError(T("Only a won bid can become a job - mark it won first", "Solo una propuesta ganada"))
    if b.job_id:
        raise ai_ops.ops.ConflictError(f"This bid is already job {b.job_id}")
    clean = {"bid_id": b.id}
    for k in ("job_number", "project_type"):
        if a.get(k):
            clean[k] = a[k]
    if not b.estimate_id:
        pt = clean.get("project_type") or b.project_type
        if pt not in ("commercial", "residential"):
            raise ai_ops.ops.ValidationError(T("Commercial or residential? (MS contractor's tax depends on it)", "¿Comercial o residencial?"))
        if not clean.get("job_number"):
            raise ai_ops.ops.ValidationError(T("What job number should the new job get?", "¿Qué número de obra?"))
    how = (T(f"through estimate #{b.estimate_id} (budget lines come across)", f"por el estimado #{b.estimate_id}")
           if b.estimate_id else T(f"as new job {clean.get('job_number')}", f"como obra nueva {clean.get('job_number')}"))
    amt = _usd(b.amount) if b.amount is not None else "-"
    return _card([T(f"Turn won bid #{b.id} {b.project_name} ({amt}) into a job {how}",
                    f"Convertir la propuesta ganada #{b.id} {b.project_name} en obra {how}")]), clean


def x_convert_bid_to_job(db, p, provider, a):
    a = dict(a)
    return bids_svc.convert_to_job(db, p.company_id, int(a.pop("bid_id")), a, _who(p, provider), "ai")


# ---- v8.64.0: bid leveling (read the comparison; changes go through a confirm card)
def _lvl_text(L):
    rows = []
    for g in L["groups"]:
        rows.append(f"{g['label']}: low {_usd(g['low_quote']) if g['low_quote'] is not None else '-'}"
                    f" ({', '.join(g['low_subs']) or 'no quotes'}), spread {_usd(g['spread']) if g['spread'] is not None else '-'},"
                    f" picked {g['selected_sub'] or 'none'}")
        for s in g["subs"]:
            extra = "".join(x for x in [f"; includes: {s['inclusions']}" if s["inclusions"] else "",
                                        f"; excludes: {s['exclusions']}" if s["exclusions"] else ""] )
            rows.append(f"  - {s['sub_name']} (invite #{s['invite_id']}): {s['status'].replace('_', ' ')}"
                        + (f", {_usd(s['quote_amount'])}" if s["quote_amount"] is not None else "")
                        + (" [LOW]" if s["is_low"] else "") + (" [PICKED]" if s["selected"] else "") + extra)
    return rows


def t_bid_leveling(db, p, a):
    from . import bid_leveling as lvl
    try:
        bid_id = int(a.get("bid_id"))
    except (TypeError, ValueError):
        raise ai_ops.ops.ValidationError(T("Which bid? (bid_id from list_bids)", "¿Cuál propuesta?"))
    L = lvl.leveling(db, p.company_id, bid_id)
    return {**L, "summary_lines": _lvl_text(L), "pdf": f"/v1/bids/{bid_id}/leveling.pdf", "how_to_cite": "Bids tab > Level quotes"}


def _lvl_invite(db, p, a):
    from . import bids as _b
    try:
        iid = int(a.get("invite_id"))
    except (TypeError, ValueError):
        raise ai_ops.ops.ValidationError(T("Which sub? (invite_id from bid_leveling)", "¿Cuál subcontratista?"))
    return _b.get_invite(db, p.company_id, iid)


def d_update_bid_leveling(db, p, a):
    i = _lvl_invite(db, p, a)
    ch = {k: a[k] for k in ("scope", "csi_division", "inclusions", "exclusions", "selected") if k in a and a[k] is not None}
    if not ch:
        raise ai_ops.ops.ValidationError(T("What should change? scope, inclusions, exclusions or selected", "¿Qué cambiar?"))
    rows = [T(f"Bid leveling - {i.sub_name} on bid #{i.bid_id}", f"Comparar propuestas - {i.sub_name}")]
    labels = {"scope": ("Scope", "Alcance"), "csi_division": ("CSI division", "División CSI"),
              "inclusions": ("Inclusions", "Incluye"), "exclusions": ("Exclusions", "Excluye")}
    for k, (en, es) in labels.items():
        if k in ch:
            old = getattr(i, k) or "-"
            rows.append(T(f"{en}: {old} -> {ch[k] or '-'}", f"{es}: {old} -> {ch[k] or '-'}"))
    if "selected" in ch:
        want = ch["selected"] in (True, "true", "True", 1, "1", "yes")
        ch["selected"] = want
        rows.append(T(f"Picked for this scope: {'yes' if i.selected else 'no'} -> {'yes' if want else 'no'}",
                      f"Elegido: {'sí' if want else 'no'}"))
        if want:
            rows.append(T("Any other sub picked for the same CSI division / scope is unpicked.",
                          "Cualquier otro sub elegido para el mismo alcance se quita."))
    return _card(rows), {"invite_id": i.id, **ch}


def x_update_bid_leveling(db, p, provider, a):
    from . import bid_leveling as lvl
    a = dict(a)
    return lvl.update_leveling(db, p.company_id, int(a.pop("invite_id")), a, _who(p, provider), "ai")


# ---- v8.64.0: bid proposal (read; changes through a confirm card)
def _prop_bid_id(a):
    try:
        return int(a.get("bid_id"))
    except (TypeError, ValueError):
        raise ai_ops.ops.ValidationError(T("Which bid? (bid_id from list_bids)", "¿Cuál propuesta?"))


def t_bid_proposal(db, p, a):
    from . import bid_proposal as bp
    P = bp.proposal(db, p.company_id, _prop_bid_id(a))
    lines = [f"{P['project_name']} - {P['project_type'] or 'contract type not chosen'}"]
    for d in P["divisions"]:
        lines.append(f"{d['label']}: {_usd(d['total'])}")
    lines.append(f"General conditions {_usd(P['general_conditions'])}; cost subtotal {_usd(P['cost_subtotal'])}")
    lines.append(f"Overhead {P['overhead_pct']:g}% {_usd(P['overhead_amount'])}; markup {P['markup_pct']:g}% {_usd(P['markup_amount'])}; "
                 f"fee {P['fee_pct']:g}% {_usd(P['fee_amount'])}; contingency {P['contingency_pct']:g}% {_usd(P['contingency_amount'])}")
    lines.append(f"Pre-tax total {_usd(P['pre_tax_total'])}")
    if P["ms_tax_applies"]:
        lines.append(f"{P['ms_tax_label']}: {_usd(P['ms_contractor_tax'])}")
    else:
        lines.append(P["ms_tax_reason"])
    lines.append(f"Total proposal price {_usd(P['total'])}; valid {P['validity_days']} days")
    return {**P, "summary_lines": lines, "pdf": f"/v1/bids/{P['bid_id']}/proposal.pdf", "how_to_cite": "Bids tab > Proposal"}


_PROP_KEYS = ("overhead_pct", "markup_pct", "fee_pct", "contingency_pct", "general_conditions", "validity_days",
              "cover_letter", "self_items", "alternates", "exclusions_extra", "inclusions_extra")


def d_update_bid_proposal(db, p, a):
    from . import bid_proposal as bp
    bid_id = _prop_bid_id(a)
    b = bids_svc.get_bid(db, p.company_id, bid_id)
    ch = {k: a[k] for k in _PROP_KEYS if k in a and a[k] is not None}
    if not ch:
        raise ai_ops.ops.ValidationError(T("What should change on the proposal?", "¿Qué cambiar en la propuesta?"))
    cur = bp.get_settings(b)
    before = bp.proposal(db, p.company_id, bid_id)
    rows = [T(f"Bid proposal - bid #{b.id} {b.project_name}", f"Propuesta - #{b.id} {b.project_name}")]
    names = {"overhead_pct": "Overhead %", "markup_pct": "Markup %", "fee_pct": "Fee %", "contingency_pct": "Contingency %",
             "general_conditions": "General conditions", "validity_days": "Validity (days)", "cover_letter": "Cover letter",
             "self_items": "Self-performed items", "alternates": "Alternates", "exclusions_extra": "Extra exclusions",
             "inclusions_extra": "Extra inclusions"}
    for k, v in ch.items():
        old = cur.get(k)
        if isinstance(v, list):
            v = "; ".join(f"{x.get('description')} {_usd(x.get('amount'))}" for x in v if isinstance(x, dict)) or "(none)"
            old = "; ".join(f"{x.get('description')} {_usd(x.get('amount'))}" for x in (old or [])) or "(none)"
        if k == "cover_letter":
            old, v = (str(old or "")[:60] or "-"), str(v)[:120]
        rows.append(f"{names[k]}: {old} -> {v}")
    rows.append(T(f"Current total proposal price: {_usd(before['total'])}. The new total is shown after Confirm.",
                  "Total actual: " + _usd(before["total"])))
    return _card(rows), {"bid_id": bid_id, **ch}


def x_update_bid_proposal(db, p, provider, a):
    from . import bid_proposal as bp
    a = dict(a)
    return bp.save_settings(db, p.company_id, int(a.pop("bid_id")), a, _who(p, provider), "ai")


# ---- pay rates (summary with old / new / effective date, then Confirm; audit trail; payroll.setup only)
def d_change_pay_rate(db, p, a):
    try:
        eid = int(a.get("employee_id"))
    except (TypeError, ValueError):
        raise ai_ops.ops.ValidationError(T("Which employee? (employee_id)", "¿Qué empleado?"))
    emp = db.get(ai_ops.m.Employee, eid)
    if emp is None or emp.company_id != p.company_id:
        raise ai_ops.ops.NotFoundError(f"Employee {eid} not found")
    ep = pr_svc._ep(db, p.company_id, eid, create=False)
    if ep is None:
        raise ai_ops.ops.ValidationError(T(f"{emp.name} isn't set up for payroll yet - do that on the Payroll setup screen",
                                           f"{emp.name} no está en nómina todavía"))
    kind = "salary_per_period" if (a.get("rate_type") == "salary" or ep.pay_type == "salary") else "hourly_rate"
    new = ar_payments._d(a.get("new_rate"))
    if new <= 0:
        raise ai_ops.ops.ValidationError(T("The new rate must be more than $0", "La nueva tarifa debe ser mayor que $0"))
    old = getattr(ep, kind)
    eff = a.get("effective_date") or _date.today().isoformat()
    try:
        effd = _date.fromisoformat(str(eff)[:10])
    except ValueError:
        raise ai_ops.ops.ValidationError("effective_date must be YYYY-MM-DD")
    if effd > _date.today():
        raise ai_ops.ops.ValidationError(T("Future-dated rate changes aren't supported yet - confirm it on or after "
                                           f"{effd.isoformat()}", "Los cambios con fecha futura aún no se admiten"))
    if old is not None and ar_payments._d(old) == new:
        raise ai_ops.ops.ValidationError(T("That's already the rate", "Esa ya es la tarifa"))
    label = "Hourly rate" if kind == "hourly_rate" else "Salary per pay period"
    olds = _usd(old) if old is not None else T("(none)", "(ninguna)")
    rows = [T(f"Change {emp.name}'s pay rate", f"Cambiar la tarifa de {emp.name}"),
            T(f"{label}: {olds} -> {_usd(new)}", f"{label}: {olds} -> {_usd(new)}"),
            T(f"Effective: {effd.isoformat()}", f"Vigente: {effd.isoformat()}"),
            T("Applies to payroll runs started or recalculated after Confirm. Logged in the audit trail.",
              "Aplica a nóminas iniciadas o recalculadas después de confirmar. Queda en el registro.")]
    return _card(rows), {"employee_id": eid, "field": kind, "old_rate": str(old) if old is not None else None,
                         "new_rate": str(new), "effective_date": effd.isoformat()}


def x_change_pay_rate(db, p, provider, a):
    who = _who(p, provider)
    out = pr_svc.update_employee(db, p.company_id, int(a["employee_id"]), {a["field"]: a["new_rate"]}, who, "ai")
    ai_ops.ops.audit(db, p.company_id, "payroll.rate_change", "employee", int(a["employee_id"]), who, "ai",
                     {"field": a["field"], "old_rate": a.get("old_rate"), "new_rate": a["new_rate"],
                      "effective_date": a["effective_date"]})
    return {"employee_id": out.get("employee_id"), "name": out.get("name"), "pay_type": out.get("pay_type"),
            "hourly_rate": out.get("hourly_rate"), "salary_per_period": out.get("salary_per_period"),
            "effective_date": a["effective_date"]}


_BID_PERM = ("estimates.manage",)
_DUE = _STR("Due date and time, YYYY-MM-DD HH:MM Central (date only = 5:00 PM)")
ai_ops._reg("list_bids", _BID_PERM, "Bids: project, owner / GC, due date/time (due-soon and overdue flags), estimate and amount, "
            "invited subs and their status / quotes, outcome (read only).",
            _OBJ({"outcome": _STR("Optional: pending, won, lost or no_bid")}), fn=t_list_bids, roles=_ALL5)
ai_ops._reg("create_bid", _BID_PERM, "PROPOSE a new bid (confirm card), optionally inviting subs by name.",
            _OBJ({"project_name": _STR("Project / job name"), "owner_gc": _STR("Owner or GC"), "project_type": _STR("commercial or residential"),
                  "location": _STR("City / address"), "due_at": _DUE, "estimate_id": _INT("Linked estimate id"),
                  "amount": {"type": "number", "description": "Bid amount"}, "notes": _STR("Notes"),
                  "invite_subs": {"type": "array", "items": {"type": "string"}, "description": "Sub names to invite"}},
                 ["project_name", "due_at"]), d=d_create_bid, x=x_create_bid, roles=_ALL5)
ai_ops._reg("update_bid", _BID_PERM, "PROPOSE a change to a bid: due date, amount, estimate, outcome (pending / won / lost / "
            "no_bid) and notes (confirm card).",
            _OBJ({"bid_id": _INT("Bid id"), "project_name": _STR("Name"), "owner_gc": _STR("Owner / GC"),
                  "project_type": _STR("commercial or residential"), "location": _STR("Location"), "due_at": _DUE,
                  "estimate_id": _INT("Estimate id"), "amount": {"type": "number", "description": "Amount"},
                  "outcome": _STR("pending, won, lost or no_bid"), "outcome_note": _STR("Why won / lost"), "notes": _STR("Notes")},
                 ["bid_id"]), d=d_update_bid, x=x_update_bid, roles=_ALL5)
ai_ops._reg("add_bid_invite", _BID_PERM, "PROPOSE inviting a sub / supplier to a bid (confirm card).",
            _OBJ({"bid_id": _INT("Bid id"), "sub_name": _STR("Sub name"), "csi_division": _STR("2-digit CSI division"),
                  "contact": _STR("Contact"), "status": _STR("invited, bidding, declined or quote_received"),
                  "quote_amount": {"type": "number", "description": "Quote amount"}, "notes": _STR("Notes")},
                 ["bid_id", "sub_name"]), d=d_add_bid_invite, x=x_add_bid_invite, roles=_ALL5)
ai_ops._reg("update_bid_invite", _BID_PERM, "PROPOSE a sub's bid status change (invited, bidding, declined, quote_received "
            "with amount) - confirm card.",
            _OBJ({"invite_id": _INT("Bid invite id (list_bids)"), "status": _STR("invited, bidding, declined or quote_received"),
                  "quote_amount": {"type": "number", "description": "Quote amount"}, "contact": _STR("Contact"),
                  "csi_division": _STR("CSI division"), "notes": _STR("Notes")}, ["invite_id"]),
            d=d_update_bid_invite, x=x_update_bid_invite, roles=_ALL5)
ai_ops._reg("bid_leveling", _BID_PERM, "Bid leveling for one bid: invited subs' quotes side by side, grouped by CSI division / "
            "scope, with the low quote, the spread, inclusions / exclusions and the sub picked for each scope (read only). "
            "The Bid leveling sheet PDF is at /v1/bids/{bid_id}/leveling.pdf.",
            _OBJ({"bid_id": _INT("Bid id (list_bids)")}, ["bid_id"]), fn=t_bid_leveling, roles=_ALL5)
ai_ops._reg("update_bid_leveling", _BID_PERM, "PROPOSE a bid leveling change for one invited sub: scope, CSI division, inclusions, "
            "exclusions, or picking / unpicking this sub for its scope (confirm card).",
            _OBJ({"invite_id": _INT("Bid invite id (bid_leveling)"), "scope": _STR("Scope within the CSI division"),
                  "csi_division": _STR("CSI division"), "inclusions": _STR("What the quote includes"),
                  "exclusions": _STR("What the quote excludes"), "selected": {"type": "boolean", "description": "Pick this sub for its scope"}},
                 ["invite_id"]), d=d_update_bid_leveling, x=x_update_bid_leveling, roles=_ALL5)
ai_ops._reg("bid_proposal", _BID_PERM, "Bid proposal (owner-facing price) built from a leveled bid: picked subs per CSI division, "
            "self-performed items, general conditions, overhead / markup / fee / contingency, MS contractor's tax when it applies, "
            "total, alternates, validity (read only). PDF at /v1/bids/{bid_id}/proposal.pdf.",
            _OBJ({"bid_id": _INT("Bid id (list_bids)")}, ["bid_id"]), fn=t_bid_proposal, roles=_ALL5)
ai_ops._reg("update_bid_proposal", _BID_PERM, "PROPOSE changes to a bid proposal: overhead / markup / fee / contingency percentages, "
            "general conditions, validity days, cover letter, self-performed items, alternates, extra inclusions / exclusions (confirm card).",
            _OBJ({"bid_id": _INT("Bid id"), "overhead_pct": {"type": "number"}, "markup_pct": {"type": "number"},
                  "fee_pct": {"type": "number"}, "contingency_pct": {"type": "number"}, "general_conditions": {"type": "number"},
                  "validity_days": _INT("Days the proposal is valid"), "cover_letter": _STR("Cover letter text"),
                  "self_items": {"type": "array", "items": {"type": "object", "properties": {"description": {"type": "string"}, "csi_division": {"type": "string"}, "amount": {"type": "number"}}}}, "alternates": {"type": "array", "items": {"type": "object", "properties": {"description": {"type": "string"}, "csi_division": {"type": "string"}, "amount": {"type": "number"}}}},
                  "inclusions_extra": _STR("Extra inclusions"), "exclusions_extra": _STR("Extra exclusions")}, ["bid_id"]),
            d=d_update_bid_proposal, x=x_update_bid_proposal, roles=_ALL5)
ai_ops._reg("convert_bid_to_job", ("estimates.manage",), "PROPOSE turning a WON bid into a job (through its estimate when linked; "
            "otherwise needs job_number and commercial / residential) - confirm card.",
            _OBJ({"bid_id": _INT("Bid id"), "job_number": _STR("New job number (no estimate linked)"),
                  "project_type": _STR("commercial or residential")}, ["bid_id"]),
            d=d_convert_bid_to_job, x=x_convert_bid_to_job, all_perms=False, roles=("owner", "pm"))
ai.TOOLS["convert_bid_to_job"]["perms"] = ("jobs.manage",)
ai_ops._reg("change_pay_rate", ("payroll.setup",), "PROPOSE changing an employee's pay rate (hourly or salary per period): the "
            "card shows the old rate, the new rate and the effective date; runs only after Confirm; logged in the audit trail. "
            "Never touches SSNs, tax settings or bank details.",
            _OBJ({"employee_id": _INT("Employee id"), "new_rate": {"type": "number", "description": "New rate"},
                  "rate_type": _STR("hourly or salary (default: the employee's pay type)"),
                  "effective_date": _STR("YYYY-MM-DD (default today; future dates not supported yet)")},
                 ["employee_id", "new_rate"]), d=d_change_pay_rate, x=x_change_pay_rate, roles=("owner", "bookkeeper"))

for _t in ai_ops.TASKS:
    if _t["task"] == "Employee setup, rates, tax settings":
        _t.update(task="Employee pay rates", coverage="end to end",
                  how="change_pay_rate (old / new / effective date, confirm, audit trail)")
ai_ops.TASKS.append({"area": "payroll", "task": "Employee setup, tax settings, SSN / bank details", "roles": ("owner", "bookkeeper"),
                     "coverage": "not possible", "how": "Payroll setup screen (sensitive ids)"})
ai_ops.TASKS.append({"area": "job setup", "task": "Bids: track, invite subs, outcome, won -> job", "roles": ("owner", "pm"),
                     "coverage": "end to end", "how": "list_bids, create_bid, update_bid, add_bid_invite, update_bid_invite, convert_bid_to_job"})
