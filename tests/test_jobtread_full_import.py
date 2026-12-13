"""Phase 23 (v8.8.0): full JobTread import - pending/draft bills, customer invoices, payments (+ paid dates), time
entries (job-less / test-job time kept on the Unassigned job, open clocks skipped), daily logs, tasks, files (photos ->
job_photos, PDFs -> DB bytes linked to the bill), idempotency - and the PERMANENT QuickBooks duplicate guard for every
JobTread-imported record. All JobTread and Intuit HTTP is mocked."""
import json

import pytest
from sqlalchemy import func, select

from backend import models as m
from backend.integrations.jobtread import JobTreadClient
from backend.services import jobtread_extras as jx
from backend.services import jobtread_sync as jts
from backend.services import qbo_sync
from tests.test_jobtread_sync import ORG, SECRET, FakePave, bill_doc, ci, make_data
from tests.test_qbo_sync import connect, links, qbo  # noqa: F401  (pytest fixture)


def full_data():
    d = make_data()
    d["job_items"]["J1"] += [ci(310, "Draft lumber", "06 10 00.05", cost=250, doc=bill_doc(5, "draft"))]
    for doc in d["documents"]:
        doc.setdefault("balance", 0 if doc["id"] == "bill1" else doc.get("cost"))
    d["documents"] += [
        {"id": "bill5", "type": "vendorBill", "status": "draft", "number": 15, "name": "Bill", "issueDate": "2026-12-10",
         "createdAt": "2026-12-11T00:00:00Z", "cost": 250, "price": 0, "tax": 0, "balance": 250,
         "account": {"id": "v2", "name": "Beach Lumber", "type": "vendor"}, "job": {"id": "J1"}},
        {"id": "inv1", "type": "customerInvoice", "status": "approved", "number": 236, "name": "Invoice",
         "issueDate": "2026-01-28", "dueDate": "2026-01-28", "createdAt": "2026-12-11T00:00:00Z", "cost": 0,
         "price": 100000, "tax": 0, "balance": 0, "amountPaid": 100000, "description": "Ozerden Draw # 1",
         "account": {"id": "c1", "name": "Ozerden Residence", "type": "customer"}, "job": {"id": "J1"}}]
    d["payments"] = [
        {"id": "p1", "amount": 100000, "type": "credit", "paidAt": "2026-02-01T18:00:00Z", "createdAt": "2026-12-11T00:00:00Z",
         "description": "Draw 1 check", "account": {"id": "c1", "name": "Ozerden Residence", "type": "customer"},
         "documentPayments": {"nodes": [{"id": "dp1", "amount": 100000, "document": {
             "id": "inv1", "type": "customerInvoice", "number": 236, "status": "approved", "job": {"id": "J1"}}}]}},
        {"id": "p2", "amount": 1050, "type": "debit", "paidAt": "2026-02-18T18:00:00Z", "createdAt": "2026-12-11T00:00:00Z",
         "description": "Check #213", "account": {"id": "v1", "name": "Phillips Building Supply", "type": "vendor"},
         "documentPayments": {"nodes": [{"id": "dp2", "amount": 1050, "document": {
             "id": "bill1", "type": "vendorBill", "number": 10, "status": "approved", "job": {"id": "J1"}}}]}}]
    te = lambda i, job, user, start, end, minutes, notes=None: {
        "id": f"te{i}", "type": "Standard", "notes": notes, "minutes": minutes, "startedAt": start, "endedAt": end,
        "isApproved": False, "job": {"id": job, "number": "x"} if job else None, "user": {"id": f"u{user}", "name": user},
        "costItem": None}
    d["time_entries"] = [te(1, "J1", "Israel Broussard", "2026-11-11T12:40:00Z", "2026-11-11T20:40:00Z", 480, "30 minute lunch"),
                         te(2, None, "Erik Jackson", "2026-11-12T13:00:00Z", "2026-11-12T18:00:00Z", 300),
                         te(3, "J2", "Hailey Hungerford", "2026-12-05T14:00:00Z", "2026-12-05T15:00:00Z", 60),
                         te(4, "J1", "Hailey Hungerford", "2026-12-11T15:00:00Z", None, 2455)]
    d["daily_logs"] = [{"id": "dl1", "date": "2026-11-20", "notes": "Met with brick layers", "createdAt": "2026-11-20T18:23:27Z",
                        "job": {"id": "J4"}, "user": {"id": "u3", "name": "Hailey Hungerford"}}]
    d["tasks"] = [{"id": "t1", "name": "Window Installation - Ozerden", "description": "Finalize windows", "startDate": "2026-11-12",
                   "endDate": "2026-11-12", "progress": None, "completed": 0, "isToDo": False, "createdAt": "2026-11-12T01:50:50Z",
                   "job": None, "assignedMemberships": {"nodes": [{"user": {"name": "Israel Broussard"}}]}},
                  {"id": "t2", "name": "Clean the shop", "description": None, "startDate": None, "endDate": None,
                   "progress": 0.5, "completed": 0, "isToDo": True, "createdAt": "2026-11-13T01:50:50Z", "job": None,
                   "assignedMemberships": {"nodes": []}}]
    f = lambda i, name, mime, job=None, doc=None, folder=None: {
        "id": f"f{i}", "name": name, "type": mime, "size": 1000, "folder": folder, "description": None,
        "createdAt": "2026-11-12T23:23:25Z", "job": {"id": job} if job else None, "document": doc,
        "url": f"https://cdn.jobtread.com/f{i}"}
    d["files"] = [f(1, "Phillips INV 388659", "application/pdf", "J1", {"id": "bill1", "type": "vendorBill", "number": 10}),
                  f(2, "First day of Window Installation", "image/jpeg"),
                  f(3, "Photo 1", "image/jpeg", "J1"),
                  f(4, "Budget.xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "J1", folder="Budget"),
                  f(5, "Draw 1", "application/pdf", "J1", {"id": "inv1", "type": "customerInvoice", "number": 236})]
    return d


class FullPave(FakePave):
    EXTRA = (("payments", "payments"), ("timeEntries", "time_entries"), ("dailyLogs", "daily_logs"), ("tasks", "tasks"),
             ("files", "files"))

    def __call__(self, client, payload):
        out = super().__call__(client, payload)
        o = payload["query"].get("organization")
        if o:
            for field, key in self.EXTRA:
                if field in o:
                    rows = self.data[key]
                    if field == "files" and "url" not in o[field]["nodes"]:
                        rows = [{k: v for k, v in r.items() if k != "url"} for r in rows]
                    out["organization"][field] = self._page(rows, o[field])
        return out


@pytest.fixture()
def pave(monkeypatch):
    monkeypatch.setenv("JOBTREAD_GRANT_KEY", SECRET)
    jts._STATUS_CACHE.clear()
    fake = FullPave(full_data())
    monkeypatch.setattr(JobTreadClient, "_post", lambda self, payload: fake(self, payload))
    monkeypatch.setattr(JobTreadClient, "download", lambda self, url, mx: (b"\xff\xd8\xffJPEG" if "f2" in url or "f3" in url
                                                                          else b"%PDF-1.4 " + url.encode()))
    return fake


def _db():
    from backend.database import SessionLocal
    return SessionLocal()


def _sync(cid):
    with _db() as s:
        r = jts.sync(s, cid, True)
        s.commit()
        return r


TABLES = (m.Job, m.Receipt, m.CustomerInvoice, m.ExternalPayment, m.TimesheetEntry, m.DailyLog, m.ScheduleTask,
          m.StoredFile, m.Employee, m.ExternalRecord, m.JobPhoto)


def _counts():
    with _db() as s:
        return {t.__tablename__: s.scalar(select(func.count()).select_from(t)) for t in TABLES}


def test_full_import_counts_and_placement(seeded, pave):
    cid = seeded["company_id"]
    r = _sync(cid)
    assert r["unapproved_bills_created"] == 2 and r["unapproved_bills_pending"] == 1 and r["unapproved_bills_draft"] == 1
    assert r["invoices_created"] == 1 and r["payments_created"] == 2 and r["payment_applications"] == 2
    assert r["time_entries_created"] == 3 and r["time_entries_open_skipped"] == 1
    assert r["time_entries_unassigned"] == 1 and r["time_entries_from_test_jobs"] == 1 and r["time_hours"] == 14.0
    assert r["daily_logs_created"] == 1 and r["tasks_created"] == 2 and r["tasks_matched_by_title"] == 1
    assert r["tasks_matched_by_unassigned"] == 1 and r["files_registered"] == 5 and r["files_pending_download"] == 5
    with _db() as s:
        oz = s.scalar(select(m.Job).where(m.Job.jobtread_job_id == "J1"))
        un = s.scalar(select(m.Job).where(m.Job.job_number == jx.UNASSIGNED_NUMBER))
        assert un is not None and un.status == "active"
        pend = {x.jobtread_document_id: x for x in s.scalars(select(m.Receipt).where(m.Receipt.status == "pending",
                                                                                   m.Receipt.jobtread_document_id.is_not(None)))}
        assert set(pend) == {"bill3", "bill5"} and pend["bill5"].description.startswith("[JobTread DRAFT]")
        assert "draft" in pend["bill5"].review_note and float(pend["bill3"].amount) == 999.0
        b1 = s.scalars(select(m.Receipt).where(m.Receipt.jobtread_document_id == "bill1")).all()
        assert {x.paid_date.isoformat() for x in b1} == {"2026-02-18"}               # paid in full -> AP closed
        assert all(x.paid_date is None for x in s.scalars(select(m.Receipt).where(m.Receipt.jobtread_document_id == "bill2")))
        inv = s.scalar(select(m.CustomerInvoice))
        assert inv.job_id == oz.id and inv.invoice_number == "236" and inv.draw_number == 1 and inv.status == "paid"
        assert float(inv.gross_amount) == float(inv.net_amount) == 100000.0 and float(inv.retainage_amount) == 0
        assert inv.paid_date.isoformat() == "2026-02-01"
        p1 = s.scalar(select(m.ExternalPayment).where(m.ExternalPayment.external_id == "p1"))
        assert p1.job_id == oz.id and p1.applications[0]["local_type"] == "invoice" and p1.applications[0]["local_ids"] == [inv.id]
        p2 = s.scalar(select(m.ExternalPayment).where(m.ExternalPayment.external_id == "p2"))
        assert p2.applications[0]["local_type"] == "receipt" and len(p2.applications[0]["local_ids"]) == 2
        ts = {t.notes.split(" CT")[0][-8:]: t for t in s.scalars(select(m.TimesheetEntry).where(m.TimesheetEntry.notes.like("JobTread%")))}
        by_job = sorted((t.job_id, float(t.regular_hours), t.status) for t in ts.values())
        assert by_job == sorted([(oz.id, 8.0, "pending"), (un.id, 5.0, "pending"), (un.id, 1.0, "pending")])
        assert any("skipped test/template job" in t.notes for t in ts.values())
        assert any("no job in JobTread" in t.notes for t in ts.values())
        israel = s.scalar(select(m.TimesheetEntry).where(m.TimesheetEntry.job_id == oz.id, m.TimesheetEntry.notes.like("JobTread%")))
        assert israel.work_date.isoformat() == "2026-11-11" and "06:40 AM-02:40 PM CT" in israel.notes and israel.employee.name == "Israel Broussard"
        dl = s.scalar(select(m.DailyLog))
        assert dl.log_date == "2026-11-20" and dl.job.jobtread_job_id == "J4" and "Hailey" in dl.created_by
        tasks = {t.title: t for t in s.scalars(select(m.ScheduleTask))}
        assert tasks["Window Installation - Ozerden"].job_id == oz.id and tasks["Window Installation - Ozerden"].assigned_trade == "Israel Broussard"
        assert tasks["Clean the shop"].job_id == un.id and tasks["Clean the shop"].percent_complete == 50
        files = {f.name: f for f in s.scalars(select(m.StoredFile))}
        assert files["First day of Window Installation"].job_id == un.id and files["Phillips INV 388659"].linked_type == "vendor_bill"
        assert files["Draw 1"].invoice_id == inv.id and files["Budget.xlsx"].folder == "Budget"


def test_full_import_is_idempotent(seeded, pave):
    cid = seeded["company_id"]
    _sync(cid)
    first = _counts()
    r2 = _sync(cid)
    assert _counts() == first                                              # ZERO duplicates on a re-run
    assert r2["unapproved_bills_created"] == 0 and r2["invoices_created"] == 0 and r2["payments_created"] == 0
    assert r2["time_entries_created"] == 0 and r2["daily_logs_created"] == 0 and r2["tasks_created"] == 0
    assert r2["files_registered"] == 0 and r2["invoices_unchanged"] == 1 and r2["time_entries_unchanged"] == 3


def test_pending_bill_turns_approved_in_place_and_office_approval_is_kept(seeded, pave):
    cid = seeded["company_id"]
    _sync(cid)
    with _db() as s:
        ids3 = sorted(x.id for x in s.scalars(select(m.Receipt).where(m.Receipt.jobtread_document_id == "bill3")))
        b5 = s.scalars(select(m.Receipt).where(m.Receipt.jobtread_document_id == "bill5")).all()
        for x in b5:                                                        # the office approves the draft bill here
            x.status, x.approved_by = "approved", "Beth"
        s.commit()
    next(d for d in pave.data["documents"] if d["id"] == "bill3")["status"] = "approved"
    r = _sync(cid)
    with _db() as s:
        rows3 = s.scalars(select(m.Receipt).where(m.Receipt.jobtread_document_id == "bill3")).all()
        assert sorted(x.id for x in rows3) == ids3 and {x.status for x in rows3} == {"approved"}   # same rows, no dupes
        assert {x.status for x in s.scalars(select(m.Receipt).where(m.Receipt.jobtread_document_id == "bill5"))} == {"approved"}
    assert r["unapproved_bills_kept_office_approval"] == 1


def test_files_download_photos_pdfs_and_receipt_view(seeded, pave, monkeypatch):
    cid = seeded["company_id"]
    _sync(cid)
    with _db() as s:
        out = jx.download_files(s, cid, JobTreadClient(), limit=3)
        s.commit()
        assert out["attempted"] == 3 and out["remaining"] == 2
        out2 = jx.download_files(s, cid, JobTreadClient(), limit=10)
        s.commit()
        assert out2["attempted"] == 2 and out2["remaining"] == 0 and out["errors"] == out2["errors"] == 0
        assert out["photos"] + out2["photos"] == 2 and out["stored"] + out2["stored"] == 3
        assert jx.download_files(s, cid, JobTreadClient())["attempted"] == 0               # nothing left - idempotent
        assert s.scalar(select(func.count(m.JobPhoto.id)).where(m.JobPhoto.uploaded_by_name == "JobTread import")) == 2
        r = s.scalar(select(m.Receipt).where(m.Receipt.jobtread_document_id == "bill1"))
        assert r.file_path.startswith("stored:")
        rid = r.id
    _sync(cid)                                                                # re-sync keeps the files / photos
    with _db() as s:
        assert s.scalar(select(func.count(m.JobPhoto.id)).where(m.JobPhoto.uploaded_by_name == "JobTread import")) == 2
        assert s.scalar(select(func.count(m.StoredFile.id)).where(m.StoredFile.status == "pending")) == 0
    from fastapi.testclient import TestClient
    from backend.api.main import app
    with TestClient(app) as c:
        res = c.get(f"/v1/receipts/{rid}/file")
        assert res.status_code == 200 and res.content.startswith(b"%PDF") and res.headers["content-type"] == "application/pdf"
        files = c.get("/v1/jobtread-files", params={"receipt_id": rid}).json()
        assert len(files) == 1 and files[0]["download_url"]
        assert c.get(files[0]["download_url"]).content.startswith(b"%PDF")
        pays = c.get("/v1/jobtread-payments").json()
        assert {p["type"] for p in pays} == {"credit", "debit"}


def test_download_refuses_non_jobtread_hosts():
    with pytest.raises(Exception, match="not hosted by JobTread"):
        JobTreadClient(api_key="x").download("https://evil.example.com/a.pdf", 10)


# ----------------------------------------------------------------------------- QuickBooks duplicate guard
def _approve_everything():
    with _db() as s:
        for t in s.scalars(select(m.TimesheetEntry).where(m.TimesheetEntry.notes.like("JobTread%"))):
            t.status = "approved"
        for r in s.scalars(select(m.Receipt).where(m.Receipt.jobtread_document_id.is_not(None))):
            r.status = "approved"
        s.commit()


def _jt_local_ids(local_type):
    with _db() as s:
        return set(s.scalars(select(m.ExternalRecord.local_id).where(m.ExternalRecord.local_type == local_type,
                                                                   m.ExternalRecord.block_qbo.is_(True))))


def test_qbo_preview_and_sync_never_push_jobtread_records_even_with_guard_off(qbo, seeded, pave):
    cid = seeded["company_id"]
    _sync(cid)
    _approve_everything()                                                   # worst case: everything approved here
    connect(skip=False)                                                     # ...and 'Skip JobTread bills' turned OFF
    receipts, sheets, invoices, jobs = (_jt_local_ids(t) for t in ("receipt", "timesheet", "invoice", "job"))
    assert len(receipts) >= 5 and len(sheets) == 3 and len(invoices) == 1 and len(jobs) == 1
    with _db() as s:
        pv = qbo_sync.preview(s, cid)
    by = {(i["local_type"], i["local_id"]): i for i in pv["items"]}
    for lt, ids in (("receipt", receipts), ("timesheet", sheets), ("invoice", invoices), ("job", jobs)):
        for i in ids:
            assert by[(lt, i)]["action"] == "skipped_jobtread", (lt, i)
    assert not any(i["local_type"] not in qbo_sync.ENTITY_FOR for i in pv["items"])          # payments are never candidates
    with _db() as s:
        res = qbo_sync.sync(s, cid)
        s.commit()
    for lt, ids in (("receipt", receipts), ("timesheet", sheets), ("invoice", invoices), ("job", jobs)):
        for i in ids:
            ln = links(local_type=lt, local_id=i)
            assert ln and ln[0].status == "skipped_jobtread" and ln[0].qbo_id is None, (lt, i)
    posted = json.dumps([c[2] for c in qbo.calls if c[0] == "POST"])
    for word in ("Phillips Building Supply", "Beach Lumber", "Draw # 1", "JobTread time", "Israel Broussard",
                 "Erik Jackson", "Hailey Hungerford", jx.UNASSIGNED_NAME):
        assert word not in posted, word
    with _db() as s:                                                         # a second sync still posts nothing
        qbo_sync.sync(s, cid)
        s.commit()
    assert json.dumps([c[2] for c in qbo.calls if c[0] == "POST"]).count("Phillips Building Supply") == 0


def test_qbo_auto_sync_on_approval_skips_jobtread_records(qbo, seeded, pave):
    from backend.services import operations as ops
    cid = seeded["company_id"]
    _sync(cid)
    connect(skip=False)
    with _db() as s:
        r = s.scalar(select(m.Receipt).where(m.Receipt.jobtread_document_id == "bill3"))
        ops.set_receipt_status(s, cid, r.id, "approved", "Beth", None, "web")
        s.commit()
        rid = r.id
    assert links(local_type="receipt", local_id=rid)[0].status == "skipped_jobtread"
    assert "Beach Lumber" not in json.dumps([c[2] for c in qbo.calls if c[0] == "POST"])


def test_non_jobtread_records_still_push(qbo, seeded, pave):
    """The guard is precise: ordinary Contractor Ops records keep syncing to QuickBooks."""
    cid = seeded["company_id"]
    _sync(cid)
    connect()
    with _db() as s:
        res = qbo_sync.sync(s, cid)
        s.commit()
    assert res["counts"].get("synced", 0) > 0
    assert qbo_sync.is_jobtread_historical(_db(), cid, "receipt", 10 ** 9) is False


def test_sync_team_false_leaves_logins_untouched(seeded, pave):
    cid = seeded["company_id"]
    with _db() as s:
        before = {u.username: (u.display_name, u.jobtread_user_id, u.role) for u in s.scalars(select(m.UserAccount))}
        r = jts.sync(s, cid, True, sync_team=False)
        s.commit()
        after = {u.username: (u.display_name, u.jobtread_user_id, u.role) for u in s.scalars(select(m.UserAccount))}
    assert after == before and r["employees"] == [] and r["invoices_created"] == 1
