"""Phase 23 (v8.8.0): the rest of JobTread -> Contractor Ops (read-only on the JobTread side, idempotent here).

  customer invoices -> customer_invoices        (status paid when JobTread balance is 0, retainage 0, never re-billed)
  payments          -> external_payments        (+ receipts.paid_date / customer_invoices.paid_date when fully paid)
  time entries      -> timesheet_entries        (finished entries only; job-less / test-job time goes to the
                                                  "Unassigned JobTread Time & Photos" job so no hours are lost)
  daily logs        -> daily_logs               tasks -> schedule_tasks (job, or the job named in the task title)
  files             -> stored_files metadata now; bytes downloaded in small batches by download_files()
                       (images -> job_photos, PDFs / spreadsheets -> stored_files.file_bytes, linked to the bill /
                       invoice they belong to).

Every local row is registered in external_records (source 'jobtread', block_qbo=True). services/qbo_sync.py treats a
block_qbo record as PERMANENTLY excluded from QuickBooks Online pushes - JobTread already posts its own records to QBO,
so pushing them again from here would double-post them.
"""
from __future__ import annotations

import re
from collections import defaultdict
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Any, Optional
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import models as m
from .operations import _apply_tax, audit

SOURCE = "jobtread"
LOCAL_TZ = ZoneInfo("America/Chicago")
CENT = Decimal("0.01")
ZERO = Decimal("0")
UNASSIGNED_NUMBER = "JT-UNASSIGNED"
UNASSIGNED_NAME = "Unassigned JobTread Time & Photos (Shop / Overhead)"
MAX_FILE_BYTES = 25 * 1024 * 1024
IMAGE_MIMES = ("image/jpeg", "image/png", "image/webp", "image/gif", "image/heic")


def _dec(v: Any) -> Decimal:
    return Decimal(str(v or 0)).quantize(CENT)


def _dt(v: Optional[str]) -> Optional[datetime]:
    if not v:
        return None
    try:
        return datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    except ValueError:
        return None


def _local_date(v: Optional[str]) -> Optional[date]:
    d = _dt(v)
    return d.astimezone(LOCAL_TZ).date() if d else None


def _date(v: Optional[str]) -> Optional[date]:
    if not v:
        return None
    try:
        return date.fromisoformat(str(v)[:10])
    except ValueError:
        return None


# ----------------------------------------------------------------------------- external record registry
def find_local(session: Session, company_id: int, local_type: str, external_type: str, external_id: str):
    return session.scalar(select(m.ExternalRecord).where(
        m.ExternalRecord.company_id == company_id, m.ExternalRecord.source == SOURCE,
        m.ExternalRecord.local_type == local_type, m.ExternalRecord.external_type == external_type,
        m.ExternalRecord.external_id == str(external_id)))


def register(session: Session, company_id: int, local_type: str, local_id: int, external_type: str, external_id: str,
             block_qbo: bool = True) -> m.ExternalRecord:
    row = session.scalar(select(m.ExternalRecord).where(
        m.ExternalRecord.company_id == company_id, m.ExternalRecord.source == SOURCE,
        m.ExternalRecord.local_type == local_type, m.ExternalRecord.local_id == local_id))
    if row is None:
        row = m.ExternalRecord(company_id=company_id, source=SOURCE, local_type=local_type, local_id=local_id,
                               external_type=external_type, external_id=str(external_id)[:160], block_qbo=block_qbo)
        session.add(row)
    else:
        row.external_type, row.external_id = external_type, str(external_id)[:160]
        row.block_qbo = row.block_qbo or block_qbo
    return row


def _get(session: Session, company_id: int, model, local_type: str, external_type: str, external_id: str):
    rec = find_local(session, company_id, local_type, external_type, external_id)
    if rec is None:
        return None
    obj = session.get(model, rec.local_id)
    if obj is None or obj.company_id != company_id:
        session.delete(rec)                                   # the local row was deleted by hand - start over
        session.flush()
        return None
    return obj


def _set(obj, field: str, value) -> bool:
    if getattr(obj, field) != value:
        setattr(obj, field, value)
        return True
    return False


# ----------------------------------------------------------------------------- unassigned bucket job
def unassigned_job(session: Session, company_id: int, actor: str, channel: str) -> m.Job:
    job = _get(session, company_id, m.Job, "job", "unassigned", "unassigned")
    if job is None:
        job = session.scalar(select(m.Job).where(m.Job.company_id == company_id, m.Job.job_number == UNASSIGNED_NUMBER))
    if job is None:
        job = m.Job(company_id=company_id, job_number=UNASSIGNED_NUMBER, name=UNASSIGNED_NAME,
                    client_name="Calhoun & Co (internal)", city_state="", project_type="residential", status="active",
                    pre_tax_contract_amount=ZERO)
        _apply_tax(job)
        session.add(job)
        session.flush()
        audit(session, company_id, "job.create", "job", job.id, actor, channel,
              {"source": SOURCE, "name": job.name, "reason": "JobTread time entries / photos with no (real) job"})
    register(session, company_id, "job", job.id, "unassigned", "unassigned")   # never becomes a QBO customer
    return job


# ----------------------------------------------------------------------------- payments -> paid dates
def payment_index(payments: list[dict]) -> dict[str, list[tuple[Optional[date], Decimal]]]:
    by_doc: dict[str, list] = defaultdict(list)
    for p in payments or []:
        paid = _local_date(p.get("paidAt")) or _local_date(p.get("createdAt"))
        for dp in ((p.get("documentPayments") or {}).get("nodes") or []):
            doc = (dp.get("document") or {}).get("id")
            if doc:
                by_doc[doc].append((paid, _dec(dp.get("amount"))))
    return by_doc


def doc_paid_date(doc: dict, by_doc: dict) -> Optional[date]:
    """Date the document was paid in full in JobTread (latest payment date), or None while it still has a balance."""
    if doc.get("balance") is None or _dec(doc.get("balance")) != 0:
        return None
    pays = [d for d, _a in by_doc.get(doc.get("id"), []) if d]
    if pays:
        return max(pays)
    return None


RESULT_KEYS = tuple(f"{a}_{b}" for a in ("invoices", "payments", "time_entries", "daily_logs", "tasks")
                    for b in ("created", "updated", "unchanged")) + (
    "invoices_skipped", "bill_lines_marked_paid", "payment_applications", "employees_created_for_time",
    "time_entries_open_skipped", "time_entries_unassigned", "time_entries_from_test_jobs", "time_hours",
    "tasks_matched_by_job", "tasks_matched_by_title", "tasks_matched_by_unassigned",
    "files_registered", "files_updated", "files_unchanged", "files_pending_download")


# ----------------------------------------------------------------------------- apply
def apply_extras(session: Session, company_id: int, plan: dict, job_map: dict[str, m.Job], actor: str,
                 channel: str) -> dict:
    ex = plan.get("extras") or {}
    c: dict[str, Any] = defaultdict(int)
    docs = {d["id"]: d for d in (ex.get("documents") or [])}
    by_doc = payment_index(ex.get("payments") or [])
    skipped_ids = {j["jobtread_job_id"]: j for j in plan.get("skipped_jobs") or []}
    state = {"unassigned": None}

    def bucket() -> m.Job:
        if state["unassigned"] is None:
            state["unassigned"] = unassigned_job(session, company_id, actor, channel)
        return state["unassigned"]

    # ---- customer invoices (approved ones only - drafts are not real bills to the owner yet)
    inv_local: dict[str, m.CustomerInvoice] = {}
    for d in docs.values():
        if d.get("type") != "customerInvoice" or d.get("status") != "approved":
            continue
        job = job_map.get((d.get("job") or {}).get("id"))
        if job is None:
            c["invoices_skipped"] += 1
            continue
        gross = _dec(d.get("price"))
        paid = doc_paid_date(d, by_doc)
        status = "paid" if paid or (d.get("balance") is not None and _dec(d.get("balance")) == 0 and gross > 0) else "sent"
        desc = (d.get("description") or d.get("name") or "Invoice").strip()
        mm = re.search(r"draw\s*#\s*(\d+)", desc, re.I)
        vals = {"job_id": job.id, "invoice_number": str(d.get("number") or "")[:40],
                "draw_number": int(mm.group(1)) if mm else 1, "description": desc, "gross_amount": gross,
                "retainage_pct": ZERO, "retainage_amount": ZERO, "net_amount": gross, "status": status,
                "issued_date": _date(d.get("issueDate")), "due_date": _date(d.get("dueDate")), "paid_date": paid,
                "notes": f"Imported from JobTread invoice #{d.get('number')} - historical record, never pushed to QuickBooks "
                         f"from Contractor Ops (JobTread already posts it)."}
        inv = _get(session, company_id, m.CustomerInvoice, "invoice", "customerInvoice", d["id"])
        if inv is None:
            inv = m.CustomerInvoice(company_id=company_id, **vals)
            session.add(inv)
            session.flush()
            c["invoices_created"] += 1
        else:
            ch = False
            for k, v in vals.items():
                cur = getattr(inv, k)
                if isinstance(v, Decimal):
                    if _dec(cur) != v:
                        setattr(inv, k, v)
                        ch = True
                elif cur != v:
                    setattr(inv, k, v)
                    ch = True
            c["invoices_updated" if ch else "invoices_unchanged"] += 1
        register(session, company_id, "invoice", inv.id, "customerInvoice", d["id"])
        inv_local[d["id"]] = inv
    session.flush()

    # ---- vendor bill paid dates (AP aging): every receipt row of a JobTread bill paid in full gets its paid date
    for r in session.scalars(select(m.Receipt).where(m.Receipt.company_id == company_id,
                                                     m.Receipt.jobtread_document_id.is_not(None))):
        d = docs.get(r.jobtread_document_id)
        if d is None:
            continue
        pd = doc_paid_date(d, by_doc)
        if pd is not None and r.paid_date != pd:
            r.paid_date = pd
            c["bill_lines_marked_paid"] += 1

    # ---- payments (reference rows, never pushed to QBO)
    receipt_ids_by_doc: dict[str, list[int]] = defaultdict(list)
    for rid, doc in session.execute(select(m.Receipt.id, m.Receipt.jobtread_document_id).where(
            m.Receipt.company_id == company_id, m.Receipt.jobtread_document_id.is_not(None))):
        receipt_ids_by_doc[doc].append(rid)
    for p in ex.get("payments") or []:
        apps, job_ids = [], set()
        for dp in ((p.get("documentPayments") or {}).get("nodes") or []):
            doc = dp.get("document") or {}
            did = doc.get("id")
            job = job_map.get((doc.get("job") or {}).get("id"))
            if job is not None:
                job_ids.add(job.id)
            a = {"document_id": did, "document_type": doc.get("type"), "document_number": doc.get("number"),
                 "document_status": doc.get("status"), "amount": float(_dec(dp.get("amount")))}
            if doc.get("type") == "customerInvoice" and did in inv_local:
                a.update(local_type="invoice", local_ids=[inv_local[did].id])
            elif doc.get("type") == "vendorBill" and receipt_ids_by_doc.get(did):
                a.update(local_type="receipt", local_ids=sorted(receipt_ids_by_doc[did]))
            apps.append(a)
        acct = p.get("account") or {}
        vals = {"job_id": next(iter(job_ids)) if len(job_ids) == 1 else None, "payment_type": (p.get("type") or "")[:10],
                "amount": _dec(p.get("amount")), "paid_date": _local_date(p.get("paidAt")),
                "account_name": (acct.get("name") or "")[:200], "account_type": (acct.get("type") or None),
                "description": p.get("description") or "", "applications": apps}
        row = session.scalar(select(m.ExternalPayment).where(m.ExternalPayment.company_id == company_id,
                                                             m.ExternalPayment.source == SOURCE,
                                                             m.ExternalPayment.external_id == p["id"]))
        if row is None:
            session.add(m.ExternalPayment(company_id=company_id, source=SOURCE, external_id=p["id"], **vals))
            c["payments_created"] += 1
        else:
            ch = False
            for k, v in vals.items():
                cur = getattr(row, k)
                if (isinstance(v, Decimal) and _dec(cur) != v) or (not isinstance(v, Decimal) and cur != v):
                    setattr(row, k, v)
                    ch = True
            c["payments_updated" if ch else "payments_unchanged"] += 1
        c["payment_applications"] += len(apps)
    session.flush()

    # ---- employees for time entries (matched by name; new crew rows get $0 rate until the office sets one)
    role_by_user = {}
    for mem in plan.get("employees") or []:
        role_by_user[mem["name"].lower()] = mem["mapped_role"]

    def employee(name: str) -> m.Employee:
        nm = (name or "JobTread user").strip()[:120]
        emp = session.scalar(select(m.Employee).where(m.Employee.company_id == company_id,
                                                      m.Employee.name.ilike(nm), m.Employee.active.is_(True)))
        if emp is None:
            emp = session.scalar(select(m.Employee).where(m.Employee.company_id == company_id, m.Employee.name.ilike(nm)))
        if emp is None:
            role = role_by_user.get(nm.lower(), "field")
            emp = m.Employee(company_id=company_id, name=nm, role=role if role in m.EMPLOYEE_ROLES else "field",
                             burdened_hourly_rate=ZERO)
            session.add(emp)
            session.flush()
            c["employees_created_for_time"] += 1
        return emp

    # ---- time entries
    hours_total = ZERO
    for t in ex.get("time_entries") or []:
        if not t.get("endedAt"):
            c["time_entries_open_skipped"] += 1                  # still clocked in - hours are not final yet
            continue
        start, end = _dt(t.get("startedAt")), _dt(t.get("endedAt"))
        minutes = Decimal(str(t.get("minutes"))) if t.get("minutes") is not None else \
            Decimal(str(round((end - start).total_seconds() / 60, 4)))
        hours = (minutes / 60).quantize(CENT)
        jt_job = (t.get("job") or {}).get("id")
        job = job_map.get(jt_job)
        where = ""
        if job is None:
            job = bucket()
            if jt_job and jt_job in skipped_ids:
                where = f" [JobTread job {skipped_ids[jt_job].get('name')} - skipped test/template job]"
                c["time_entries_from_test_jobs"] += 1
            else:
                where = " [no job in JobTread]"
                c["time_entries_unassigned"] += 1
        emp = employee((t.get("user") or {}).get("name"))
        ls, le = start.astimezone(LOCAL_TZ), end.astimezone(LOCAL_TZ)
        note = f"JobTread time {ls:%I:%M %p}-{le:%I:%M %p} CT{where}" + (f" - {t['notes']}" if t.get("notes") else "")
        rate = _dec(emp.burdened_hourly_rate)
        approved = bool(t.get("isApproved"))
        ts = _get(session, company_id, m.TimesheetEntry, "timesheet", "timeEntry", t["id"])
        if ts is None:
            ts = m.TimesheetEntry(company_id=company_id, job_id=job.id, csi_code="01", employee_id=emp.id,
                                  work_date=ls.date(), regular_hours=hours, overtime_hours=ZERO, hourly_rate_snapshot=rate,
                                  overtime_multiplier_snapshot=emp.overtime_multiplier or Decimal("1.5"),
                                  labor_cost=(hours * rate).quantize(CENT), notes=note[:2000],
                                  status="approved" if approved else "pending",
                                  approved_by="JobTread" if approved else None)
            session.add(ts)
            session.flush()
            c["time_entries_created"] += 1
        else:
            ch = _set(ts, "job_id", job.id) | _set(ts, "work_date", ls.date()) | _set(ts, "notes", note[:2000])
            if _dec(ts.regular_hours) != hours:
                ts.regular_hours = hours
                ts.labor_cost = (hours * _dec(ts.hourly_rate_snapshot)).quantize(CENT)
                ch = True
            if approved and ts.status == "pending":
                ts.status, ts.approved_by = "approved", "JobTread"
                ch = True
            c["time_entries_updated" if ch else "time_entries_unchanged"] += 1
        register(session, company_id, "timesheet", ts.id, "timeEntry", t["id"])
        hours_total += hours
    c["time_hours"] = float(hours_total)
    session.flush()

    # ---- daily logs
    for dl in ex.get("daily_logs") or []:
        job = job_map.get((dl.get("job") or {}).get("id")) or bucket()
        who = ((dl.get("user") or {}).get("name") or "JobTread")
        vals = {"job_id": job.id, "log_date": (dl.get("date") or "")[:10], "work_completed": dl.get("notes") or "",
                "created_by": f"{who} (JobTread)"[:120]}
        row = _get(session, company_id, m.DailyLog, "daily_log", "dailyLog", dl["id"])
        if row is None:
            row = m.DailyLog(company_id=company_id, weather="Not recorded", crew_count=0, sub_count=0, **vals)
            session.add(row)
            session.flush()
            c["daily_logs_created"] += 1
        else:
            ch = False
            for k, v in vals.items():
                ch |= _set(row, k, v)
            c["daily_logs_updated" if ch else "daily_logs_unchanged"] += 1
        register(session, company_id, "daily_log", row.id, "dailyLog", dl["id"])

    # ---- tasks -> schedule tasks
    def job_for_task(t: dict) -> tuple[m.Job, str]:
        j = job_map.get((t.get("job") or {}).get("id"))
        if j is not None:
            return j, "job"
        name = (t.get("name") or "").lower()
        hits = []
        for jj in job_map.values():
            words = [w for w in re.findall(r"[a-z0-9]+", (jj.client_name or "").lower()) if len(w) >= 4
                     and w not in ("residence", "llc", "home", "homes", "house")]
            if words and re.search(r"\b" + re.escape(words[0]) + r"\b", name):
                hits.append(jj)
        if len(hits) == 1:
            return hits[0], "title"
        return bucket(), "unassigned"

    for t in ex.get("tasks") or []:
        job, how = job_for_task(t)
        c[f"tasks_matched_by_{how}"] += 1
        start = (t.get("startDate") or (t.get("createdAt") or "")[:10] or date.today().isoformat())[:10]
        end = (t.get("endDate") or start)[:10]
        if end < start:
            end = start
        done = bool(t.get("completed"))
        pct = 100 if done else int(round(float(t.get("progress") or 0) * 100))
        status = "completed" if done else ("in_progress" if pct > 0 else "not_started")
        who = ", ".join(sorted({(n.get("user") or {}).get("name") or "" for n in
                                ((t.get("assignedMemberships") or {}).get("nodes") or [])} - {""}))
        vals = {"job_id": job.id, "title": (t.get("name") or "JobTread task")[:200], "assigned_trade": who[:200] or None,
                "start_date": start, "end_date": end, "status": status, "percent_complete": max(0, min(100, pct)),
                "notes": ((t.get("description") or "").strip() + "\n\n(Imported from JobTread)").strip()}
        row = _get(session, company_id, m.ScheduleTask, "schedule_task", "task", t["id"])
        if row is None:
            row = m.ScheduleTask(company_id=company_id, created_by="JobTread sync", **vals)
            session.add(row)
            session.flush()
            c["tasks_created"] += 1
        else:
            ch = False
            for k, v in vals.items():
                ch |= _set(row, k, v)
            c["tasks_updated" if ch else "tasks_unchanged"] += 1
        register(session, company_id, "schedule_task", row.id, "task", t["id"])

    # ---- files: metadata now (bytes come later in download_files)
    for f in ex.get("files") or []:
        doc = f.get("document") or {}
        job = job_map.get((f.get("job") or {}).get("id"))
        mime = (f.get("type") or "application/octet-stream")[:160]
        if job is None and doc.get("id") and docs.get(doc["id"]):
            job = job_map.get((docs[doc["id"]].get("job") or {}).get("id"))
        if job is None and mime in IMAGE_MIMES:
            job = bucket()                                      # job_photos needs a job: photos with none go here
        linked = {"vendorBill": "vendor_bill", "customerInvoice": "customer_invoice"}.get(doc.get("type"))
        vals = {"job_id": job.id if job else None, "name": (f.get("name") or "file")[:300], "mime": mime,
                "size_bytes": int(f.get("size") or 0), "folder": (f.get("folder") or None),
                "description": f.get("description") or None, "linked_type": linked,
                "linked_external_id": doc.get("id") if linked else None,
                "invoice_id": inv_local[doc["id"]].id if linked == "customer_invoice" and doc.get("id") in inv_local else None,
                "external_created_at": _dt(f.get("createdAt"))}
        row = session.scalar(select(m.StoredFile).where(m.StoredFile.company_id == company_id,
                                                        m.StoredFile.source == SOURCE, m.StoredFile.external_id == f["id"]))
        if row is None:
            row = m.StoredFile(company_id=company_id, source=SOURCE, external_id=f["id"], status="pending", **vals)
            if vals["size_bytes"] > MAX_FILE_BYTES:
                row.status, row.error = "too_large", f"Larger than {MAX_FILE_BYTES // (1024 * 1024)} MB - open it in JobTread"
            session.add(row)
            c["files_registered"] += 1
        else:
            ch = False
            for k, v in vals.items():
                ch |= _set(row, k, v)
            c["files_updated" if ch else "files_unchanged"] += 1
    session.flush()
    c["files_pending_download"] = len(session.scalars(select(m.StoredFile.id).where(
        m.StoredFile.company_id == company_id, m.StoredFile.source == SOURCE, m.StoredFile.status == "pending")).all())
    if state["unassigned"] is not None:
        c["unassigned_job_number"] = UNASSIGNED_NUMBER
    for k in RESULT_KEYS:
        c.setdefault(k, 0)
    return dict(c)


# ----------------------------------------------------------------------------- file bytes (small batches)
def download_files(session: Session, company_id: int, client, limit: int = 15, retry_errors: bool = False) -> dict:
    """Download up to *limit* pending JobTread files: images -> job_photos, everything else -> stored_files bytes
    (and the bill's receipt rows point at the PDF so 'View file' works). Safe to call again and again."""
    statuses = ("pending", "error") if retry_errors else ("pending",)
    todo = list(session.scalars(select(m.StoredFile).where(
        m.StoredFile.company_id == company_id, m.StoredFile.source == SOURCE, m.StoredFile.status.in_(statuses))
        .order_by(m.StoredFile.id).limit(max(1, min(int(limit), 50)))))
    out = {"attempted": len(todo), "stored": 0, "photos": 0, "errors": 0, "error_details": []}
    if not todo:
        out["remaining"] = 0
        return out
    org = client.organization()
    urls = {f["id"]: f.get("url") for f in client.list_files(org["id"], with_url=True)}
    for sf in todo:
        url = urls.get(sf.external_id)
        try:
            if not url:
                raise ValueError("File no longer exists in JobTread")
            data = client.download(url, MAX_FILE_BYTES)
            if sf.mime in IMAGE_MIMES and sf.job_id:
                ph = None
                rec = find_local(session, company_id, "job_photo", "file", sf.external_id)
                if rec is not None:
                    ph = session.get(m.JobPhoto, rec.local_id)
                if ph is None:
                    ph = m.JobPhoto(company_id=company_id, job_id=sf.job_id, uploaded_by_name="JobTread import",
                                    category="progress", caption=f"{sf.name} (from JobTread)"[:500],
                                    photo_bytes=data, photo_mime=sf.mime,
                                    created_at=sf.external_created_at or datetime.now(timezone.utc))
                    session.add(ph)
                    session.flush()
                register(session, company_id, "job_photo", ph.id, "file", sf.external_id)
                sf.photo_id, sf.status, sf.error = ph.id, "photo", None
                out["photos"] += 1
            else:
                sf.file_bytes, sf.status, sf.error = data, "stored", None
                sf.size_bytes = len(data)
                if sf.linked_type == "vendor_bill" and sf.linked_external_id:
                    for r in session.scalars(select(m.Receipt).where(
                            m.Receipt.company_id == company_id, m.Receipt.jobtread_document_id == sf.linked_external_id)):
                        if not r.file_path or r.file_path.startswith("stored:"):
                            r.file_path = f"stored:{sf.id}"
                out["stored"] += 1
        except Exception as exc:                               # noqa: BLE001 - one bad file never stops the batch
            sf.status, sf.error = "error", str(exc)[:300]
            out["errors"] += 1
            out["error_details"].append({"id": sf.id, "name": sf.name, "error": sf.error})
        session.flush()
    out["remaining"] = len(session.scalars(select(m.StoredFile.id).where(
        m.StoredFile.company_id == company_id, m.StoredFile.source == SOURCE, m.StoredFile.status == "pending")).all())
    return out


def stored_file_json(sf: m.StoredFile) -> dict:
    return {"id": sf.id, "job_id": sf.job_id, "name": sf.name, "mime": sf.mime, "size_bytes": sf.size_bytes,
            "folder": sf.folder, "linked_type": sf.linked_type, "jobtread_document_id": sf.linked_external_id,
            "invoice_id": sf.invoice_id, "photo_id": sf.photo_id, "status": sf.status, "error": sf.error,
            "created_at": sf.external_created_at.isoformat() if sf.external_created_at else None,
            "download_url": f"/v1/jobtread-files/{sf.id}/download" if sf.status == "stored" else
                            (f"/v1/job-photos/{sf.photo_id}/image" if sf.photo_id else None)}
