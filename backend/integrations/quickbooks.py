"""QuickBooks-ready CSV exports (approved items only by default).

Expenses CSV columns follow a generic QuickBooks Online bank/expense import layout; timesheet CSV is a
generic time-activity layout. Column names should be checked against the company's QuickBooks
import mapping screen on first use (QBO lets you map columns during import).
"""
from __future__ import annotations

import csv
import io

from sqlalchemy.orm import Session

from ..services.operations import get_job, list_receipts, list_timesheets

PAYMENT_ACCOUNT = {"company_card": "Company Credit Card", "cash": "Petty Cash", "check": "Checking",
                   "vendor_account": "Accounts Payable", "personal_reimbursable": "Employee Reimbursements",
                   "other": "Other"}

EXPENSE_COLUMNS = ["Date", "Vendor", "Amount", "Expense Account", "Payment Account", "Customer:Job", "Class",
                   "Memo", "Receipt ID", "Status"]
TIME_COLUMNS = ["Date", "Employee", "Customer:Job", "Service Item", "Regular Hours", "Overtime Hours",
                "Burdened Rate", "OT Multiplier", "Labor Cost", "Memo", "Entry ID", "Status"]


def _statuses(include_pending: bool) -> list[str]:
    return ["approved", "pending"] if include_pending else ["approved"]


def expenses_csv(session: Session, company_id: int, job_id: int, include_pending: bool = False) -> str:
    job = get_job(session, company_id, job_id)
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(EXPENSE_COLUMNS)
    rows = [r for s in _statuses(include_pending) for r in list_receipts(session, company_id, job.id, s, limit=2000)]
    for r in sorted(rows, key=lambda x: (x["receipt_date"], x["id"])):
        w.writerow([r["receipt_date"], r["vendor"], f"{r['amount']:.2f}", "Job Materials & Supplies",
                    PAYMENT_ACCOUNT.get(r["payment_method"], "Other"), f"{job.client_name or job.name}:{job.job_number} {job.name}",
                    f"{r['csi_code']} {r['csi_title']}", r["description"], r["id"], r["status"]])
    return buf.getvalue()


def timesheets_csv(session: Session, company_id: int, job_id: int, include_pending: bool = False) -> str:
    job = get_job(session, company_id, job_id)
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(TIME_COLUMNS)
    rows = [t for s in _statuses(include_pending) for t in list_timesheets(session, company_id, job.id, s, limit=2000)]
    for t in sorted(rows, key=lambda x: (x["work_date"], x["id"])):
        w.writerow([t["work_date"], t["employee_name"], f"{job.client_name or job.name}:{job.job_number} {job.name}",
                    f"{t['csi_code']} {t['csi_title']}", f"{t['regular_hours']:.2f}", f"{t['overtime_hours']:.2f}",
                    f"{t['hourly_rate_snapshot']:.2f}", f"{t['overtime_multiplier_snapshot']:.2f}",
                    f"{t['labor_cost']:.2f}", t["notes"], t["id"], t["status"]])
    return buf.getvalue()


BILL_COLUMNS = ["Bill Date", "Vendor", "Bill No", "Gross Amount", "Retainage Held", "Net Payable", "Expense Account",
                "Customer:Job", "Class", "Memo", "Draw ID", "Status"]


def sub_draws_csv(session: Session, company_id: int, job_id: int, include_pending: bool = False) -> str:
    """Subcontractor pay apps as vendor bills (approved + paid; add pending with include_pending).
    Gross hits job cost; retainage held is a liability (Retainage Payable) until released."""
    from ..services.contracts import list_draws
    job = get_job(session, company_id, job_id)
    keep = {"approved", "paid"} | ({"pending"} if include_pending else set())
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(BILL_COLUMNS)
    rows = [d for d in list_draws(session, company_id, job_id=job.id) if d["status"] in keep]
    for d in sorted(rows, key=lambda x: (x["invoice_date"], x["id"])):
        w.writerow([d["invoice_date"], d["subcontractor_name"], f"{job.job_number}-{d['csi_code']}-D{d['draw_number']}",
                    f"{d['gross_amount']:.2f}", f"{d['retainage_held']:.2f}", f"{d['net_payable']:.2f}",
                    "Subcontractors", f"{job.client_name or job.name}:{job.job_number} {job.name}",
                    f"{d['csi_code']} {d['csi_title']}", d["notes"], d["id"], d["status"]])
    return buf.getvalue()
