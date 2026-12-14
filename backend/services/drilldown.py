"""Interactive report drill-down (v8.10.0).

Every money number on the Job Costing screen (Budget vs Actual by CSI division, job summary cards) and on the
Accounting screens (job cost ledger, WIP) can be opened to show EXACTLY the records that add up to it:

  level 1  drilldown()      -> the rows behind one cell (date, vendor / person, description, amount, status) + their total
  level 2  record_detail()  -> one record's fields and its source document(s) (receipt / invoice photo, sub upload, clock photo ...)

Rules that keep this honest
- The rows use the same filters as the screen's own math (services/costing.py for Job Costing, services/accounting.py for the
  ledger / WIP), so they sum to the cell. The response carries cell_value + reconciled so a mismatch is visible, never silent.
- Flagged items are not in any total; they are listed separately under "excluded" so nothing seems to vanish.
- Permissions: Job Costing cells need costing.full / costing.budget AND the permission for the records inside the cell
  (receipts.view_all, labor_cost.view, subs.view, costing.full for contract values). Accounting cells need accounting.manage.
- Files are never served from here: each attachment is a url on an EXISTING authenticated route
  (/v1/receipts/{id}/file, /v1/sub-docs/{id}/file, /v1/jobtread-files/{id}/download, /v1/timeclock/punches/{id}/photo/{side}).
- Subcontracts, draws and POs have no attachment column of their own. Their documents are the Subcontractor Uploads on the job,
  matched to the subcontractor by name (shown as relation = "related", never as proof the file belongs to that exact draw).
"""
from __future__ import annotations

import mimetypes
import re
from collections import defaultdict
from decimal import Decimal
from typing import Any, Optional

from sqlalchemy import func, select
from sqlalchemy.orm import Session, defer

from .. import models as m
from ..auth import Principal
from . import accounting as acct
from .costing import job_costing
from .csi import ALL_CSI_TITLES
from .operations import NotFoundError, ValidationError, contract_summary, get_job, receipt_file_path
from .tax import money

ZERO = Decimal("0")

# metric -> (basis, title, value kind)
METRICS: dict[str, tuple[str, str, str]] = {
    "budget": ("costing", "Budget", "money"),
    "materials": ("costing", "Materials", "money"),
    "labor": ("costing", "Labor", "money"),
    "subs": ("costing", "Subcontractor draws", "money"),
    "actual": ("costing", "Actual cost", "money"),
    "variance": ("costing", "Variance (budget minus actual)", "money"),
    "committed": ("costing", "Subcontract commitments", "money"),
    "projected": ("costing", "Projected cost", "money"),
    "pending": ("costing", "Pending approvals", "count"),
    "contract": ("contract", "Revised contract (with tax)", "money"),
    "contract_pretax": ("contract", "Revised contract (pre-tax)", "money"),
    "contract_original": ("contract", "Original contract (pre-tax)", "money"),
    "contract_cos": ("contract", "Approved change orders (pre-tax)", "money"),
    "l_budget": ("ledger", "Revised budget", "money"),
    "l_committed": ("ledger", "Committed", "money"),
    "l_actual": ("ledger", "Actual cost", "money"),
    "l_pending": ("ledger", "Pending (not in actual)", "money"),
    "l_remaining": ("ledger", "Remaining budget", "money"),
    "billed": ("billing", "Billed to date", "money"),
    "retainage_receivable": ("billing", "Retainage receivable", "money"),
    "collected": ("billing", "Collected to date", "money"),
}

# which parts each metric is made of
PARTS = {
    "budget": ("budget",), "materials": ("receipts",), "labor": ("labor",), "subs": ("draws",),
    "actual": ("receipts", "labor", "draws"), "variance": ("budget", "receipts", "labor", "draws"),
    "committed": ("subcontracts",), "projected": ("receipts", "labor", "draws", "unbilled"),
    "pending": ("receipts", "labor", "draws"),
}
PART_PERM = {"budget": ("costing.full", "costing.budget"), "receipts": ("receipts.view_all",), "labor": ("labor_cost.view",),
             "draws": ("subs.view",), "subcontracts": ("subs.view",), "unbilled": ("subs.view",)}
PART_GROUP = {"budget": "Budget", "receipts": "Materials (receipts and invoices)", "labor": "Labor (timesheets)",
              "draws": "Subcontractor draws", "subcontracts": "Subcontract commitments",
              "unbilled": "Unbilled subcontract commitments"}
SOURCE_LABEL = {"manual": "Manual entry", "estimate": "Estimate import", "change_order": "Change order", "jobtread": "JobTread",
                "takeoff": "Takeoff", "estimate_conversion": "Converted estimate"}


def _d(v: Any) -> Decimal:
    return Decimal(str(v)) if v is not None else ZERO


def _f(v: Any) -> float:
    return float(money(_d(v)))


def _iso(v) -> Optional[str]:
    return v.isoformat()[:10] if v else None


def _norm(s: Optional[str]) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (s or "").lower()).strip()


def _same_party(a: Optional[str], b: Optional[str]) -> bool:
    a, b = _norm(a), _norm(b)
    if not a or not b:
        return False
    return a == b or (min(len(a), len(b)) >= 4 and (a in b or b in a))


class _Docs:
    """The job's Subcontractor Uploads (metadata only), matched to a subcontractor / vendor name."""

    def __init__(self, session: Session, company_id: int, job_id: int):
        self.docs = list(session.scalars(
            select(m.SubcontractorDocument).options(defer(m.SubcontractorDocument.file_bytes))
            .where(m.SubcontractorDocument.company_id == company_id, m.SubcontractorDocument.job_id == job_id)
            .order_by(m.SubcontractorDocument.created_at.desc(), m.SubcontractorDocument.id.desc())))
        self.vendor_by_user = {a.user_id: a.vendor_name for a in session.scalars(
            select(m.SubcontractorJobAccess).where(m.SubcontractorJobAccess.company_id == company_id,
                                                   m.SubcontractorJobAccess.job_id == job_id))}

    def for_party(self, name: Optional[str], doc_types: Optional[tuple] = None) -> list[m.SubcontractorDocument]:
        out = []
        for d in self.docs:
            if doc_types and d.doc_type not in doc_types:
                continue
            if _same_party(name, self.vendor_by_user.get(d.uploaded_by_user_id)) or _same_party(name, d.uploader_name):
                out.append(d)
        return out


def _doc_attachment(d: m.SubcontractorDocument) -> dict:
    labels = {"coi": "Certificate of insurance", "w9": "W-9", "invoice": "Invoice / pay app", "photo": "Progress photo", "other": "Other"}
    return {"name": d.title or d.file_name, "file_name": d.file_name, "mime": d.file_mime, "size": d.file_size,
            "url": f"/v1/sub-docs/{d.id}/file", "relation": "related",
            "label": f"Subcontractor upload - {labels.get(d.doc_type, d.doc_type)} - {_iso(d.created_at)} - {d.uploader_name}"}


def _row(rtype: str, rid: Any, label: str, d, who: str, desc: str, amount: Decimal, status: str, csi: Optional[str],
         group: Optional[str] = None, has_file: bool = False, related_file: bool = False) -> dict:
    return {"type": rtype, "id": rid, "label": label, "date": _iso(d), "who": who or "", "description": desc or "",
            "amount": _f(amount), "status": status, "csi_code": csi, "group": group, "has_file": bool(has_file),
            "related_file": bool(related_file and not has_file), "_a": money(amount)}


# ============================================================================= level 1
def _budget_rows(session, cid, job, code, sign=1, group=None):
    q = select(m.JobBudgetLine).where(m.JobBudgetLine.company_id == cid, m.JobBudgetLine.job_id == job.id)
    if code:
        q = q.where(m.JobBudgetLine.csi_code == code)
    out = []
    for ln in session.scalars(q.order_by(m.JobBudgetLine.csi_code, m.JobBudgetLine.id)):
        src = SOURCE_LABEL.get(ln.source, ln.source or "Budget")
        out.append(_row("budget_line", ln.id, "Budget line", ln.created_at, src, ln.description or "Budget line",
                        _d(ln.budget_amount) * sign, "change order" if ln.source == "change_order" else "budget", ln.csi_code, group))
    return out


def _receipt_rows(session, cid, job, code, statuses, sign=1, group=None, status_col=None):
    q = select(m.Receipt).where(m.Receipt.company_id == cid, m.Receipt.job_id == job.id, m.Receipt.status.in_(statuses))
    if code:
        q = q.where(m.Receipt.csi_code == code)
    out = []
    for r in session.scalars(q.order_by(m.Receipt.receipt_date, m.Receipt.id)):
        jt = (r.external_ref or "").startswith("jobtread:") or r.jobtread_document_id is not None
        out.append(_row("receipt", r.id, "Vendor bill" if jt else "Receipt", r.receipt_date, r.vendor, r.description or "",
                        _d(r.amount) * sign, r.status, r.csi_code, group, has_file=bool(r.file_path) or jt))
    return out


def _labor_rows(session, cid, job, code, statuses, sign=1, group=None):
    q = select(m.TimesheetEntry).where(m.TimesheetEntry.company_id == cid, m.TimesheetEntry.job_id == job.id,
                                       m.TimesheetEntry.status.in_(statuses))
    if code:
        q = q.where(m.TimesheetEntry.csi_code == code)
    ents = list(session.scalars(q.order_by(m.TimesheetEntry.work_date, m.TimesheetEntry.id)))
    with_photo = set()
    if ents:
        ids = [e.id for e in ents]
        for tid, a, b in session.execute(select(m.TimePunch.timesheet_id, func.length(m.TimePunch.clock_in_photo_bytes),
                                                func.length(m.TimePunch.clock_out_photo_bytes))
                                         .where(m.TimePunch.company_id == cid, m.TimePunch.timesheet_id.in_(ids))):
            if (a or 0) > 0 or (b or 0) > 0:
                with_photo.add(tid)
    out = []
    for e in ents:
        hrs = _d(e.regular_hours) + _d(e.overtime_hours)
        out.append(_row("timesheet", e.id, "Timesheet", e.work_date, e.employee.name if e.employee else "Crew",
                        f"{float(hrs):g} hrs" + (f" ({float(_d(e.overtime_hours)):g} OT)" if _d(e.overtime_hours) else "")
                        + (f" - {e.notes}" if e.notes else ""), _d(e.labor_cost) * sign, e.status, e.csi_code, group,
                        has_file=e.id in with_photo))
    return out


def _draw_rows(session, cid, job, code, statuses, docs: _Docs, sign=1, group=None):
    q = select(m.SubcontractorDraw).where(m.SubcontractorDraw.company_id == cid, m.SubcontractorDraw.job_id == job.id,
                                          m.SubcontractorDraw.status.in_(statuses))
    if code:
        q = q.where(m.SubcontractorDraw.csi_code == code)
    out = []
    for d in session.scalars(q.order_by(m.SubcontractorDraw.invoice_date, m.SubcontractorDraw.id)):
        name = d.subcontract.subcontractor_name if d.subcontract else "Subcontractor"
        out.append(_row("draw", d.id, f"Sub draw #{d.draw_number}", d.invoice_date, name,
                        f"Draw #{d.draw_number} gross (retainage held {_f(d.retainage_held):,.2f})", _d(d.gross_amount) * sign,
                        d.status, d.csi_code, group, related_file=bool(docs.for_party(name))))
    return out


def _subcontract_rows(session, cid, job, code, docs: _Docs, group=None):
    q = select(m.Subcontract).where(m.Subcontract.company_id == cid, m.Subcontract.job_id == job.id)
    if code:
        q = q.where(m.Subcontract.csi_code == code)
    return [_row("subcontract", s.id, "Subcontract", s.created_at, s.subcontractor_name, s.trade_description or "Subcontract",
                 _d(s.contract_amount), s.status, s.csi_code, group, related_file=bool(docs.for_party(s.subcontractor_name)))
            for s in session.scalars(q.order_by(m.Subcontract.csi_code, m.Subcontract.id))]


def _unbilled_rows(cost: dict, code, group=None):
    out = []
    for d in cost["divisions"]:
        if code and d["csi_code"] != code:
            continue
        if d["sub_unbilled"] > 0:
            out.append(_row("unbilled", d["csi_code"], "Unbilled commitment", None, "Subcontractors",
                            f"Committed {d['sub_committed']:,.2f} less billed {d['actual_subs']['total']:,.2f}",
                            _d(d["sub_unbilled"]), "committed", d["csi_code"], group))
    return out


def _cost_cell(cost: dict, metric: str, code: Optional[str]) -> Optional[float]:
    if code:
        d = next((x for x in cost["divisions"] if x["csi_code"] == code), None)
        if d is None:
            return 0.0
        src = {"budget": d["budget"], "materials": d["actual_materials"]["total"], "labor": d["actual_labor"]["total"],
               "subs": d["actual_subs"]["total"], "actual": d["total_actual"], "variance": d["variance"],
               "committed": d["sub_committed"], "projected": d["projected_cost"]}
        return src.get(metric)
    s = cost["summary"]
    src = {"budget": s["budget"], "materials": s["actual_materials"]["total"], "labor": s["actual_labor"]["total"],
           "subs": s["actual_subs"]["total"], "actual": s["total_actual"], "variance": s["variance"],
           "committed": s["sub_committed"], "projected": s["projected_cost"], "pending": s["pending_approvals"]["total"]}
    return src.get(metric)


def _costing_drill(session, p, cid, job, metric, code) -> dict:
    parts = PARTS[metric]
    for part in parts:
        if not p.can(*PART_PERM[part]):
            raise PermissionError(f"Your role ({p.role}) can't see the {PART_GROUP[part].lower()} behind this number")
    if metric == "pending" and code:
        raise ValidationError("Pending approvals are counted for the whole job")
    docs = _Docs(session, cid, job.id)
    cost = job_costing(session, cid, job.id)
    multi = len(parts) > 1
    grp = lambda part: PART_GROUP[part] + (" (subtracted)" if metric == "variance" and part != "budget" else "") if multi else None  # noqa: E731
    sign_actual = -1 if metric == "variance" else 1
    counted = ("pending",) if metric == "pending" else ("approved", "pending")
    rows: list[dict] = []
    excluded: list[dict] = []
    for part in parts:
        if part == "budget":
            rows += _budget_rows(session, cid, job, code, 1, grp(part))
        elif part == "receipts":
            rows += _receipt_rows(session, cid, job, code, counted, sign_actual, grp(part))
            if metric != "pending":
                excluded += _receipt_rows(session, cid, job, code, ("flagged",), 1, grp(part))
        elif part == "labor":
            rows += _labor_rows(session, cid, job, code, counted, sign_actual, grp(part))
            if metric != "pending":
                excluded += _labor_rows(session, cid, job, code, ("flagged",), 1, grp(part))
        elif part == "draws":
            st = ("pending",) if metric == "pending" else ("approved", "paid", "pending")
            rows += _draw_rows(session, cid, job, code, st, docs, sign_actual, grp(part))
            if metric != "pending":
                excluded += _draw_rows(session, cid, job, code, ("flagged",), docs, 1, grp(part))
        elif part == "subcontracts":
            rows += _subcontract_rows(session, cid, job, code, docs, grp(part))
        elif part == "unbilled":
            rows += _unbilled_rows(cost, code, grp(part))
    notes = []
    if metric in ("actual", "materials", "labor", "subs", "projected", "variance"):
        notes.append("Pending items (submitted from the field, not yet approved) are included, the same as the table. "
                     "Flagged items are not counted.")
    if metric == "subs":
        notes.append("Sub draws are gross, before retainage.")
    if metric == "variance":
        notes.append("Budget lines are added; actual costs are subtracted. A positive total is under budget.")
    if metric == "projected":
        notes.append("Projected cost = actual cost + the part of each subcontract commitment not yet billed.")
    if metric == "budget":
        notes.append("Budget includes approved change-order budget adjustments.")
    return {"rows": rows, "excluded": excluded, "cell_value": _cost_cell(cost, metric, code), "notes": notes,
            "hours": (_hours(cost, code) if metric == "labor" else None)}


def _hours(cost, code):
    if code:
        d = next((x for x in cost["divisions"] if x["csi_code"] == code), None)
        return None if d is None else d["actual_labor"]["hours_approved"] + d["actual_labor"]["hours_pending"]
    return cost["summary"]["actual_labor"]["hours"]


def _contract_drill(session, p, cid, job, metric, code) -> dict:
    if not p.can("costing.full"):
        raise PermissionError(f"Your role ({p.role}) can't see contract values")
    if code:
        raise ValidationError("Contract values are job-level")
    cs = contract_summary(session, job)
    rows: list[dict] = []
    if metric in ("contract", "contract_pretax", "contract_original"):
        rows.append(_row("contract_original", job.id, "Original contract", job.created_at, job.client_name or "Owner",
                         f"Original contract amount, pre-tax ({job.project_type})", _d(cs["original_pre_tax"]), "contract", None))
    if metric in ("contract", "contract_pretax", "contract_cos"):
        for co in session.scalars(select(m.ChangeOrder).where(m.ChangeOrder.company_id == cid, m.ChangeOrder.job_id == job.id,
                                                              m.ChangeOrder.status == "approved").order_by(m.ChangeOrder.id)):
            rows.append(_row("change_order", co.id, "Change order", co.approved_at or co.created_at, job.client_name or "Owner",
                             f"{co.co_number} {co.title}", _d(co.pre_tax_amount), co.status, co.csi_code))
    value = {"contract": cs["revised_total"], "contract_pretax": cs["revised_pre_tax"], "contract_original": cs["original_pre_tax"],
             "contract_cos": cs["approved_co_pre_tax"]}[metric]
    notes = []
    if metric == "contract":
        rows.append(_row("tax", job.id, "MS contractor's tax", None, "State of Mississippi",
                         "Contractor's tax on the revised pre-tax contract" if cs["revised_ms_tax_applies"]
                         else "No contractor's tax (residential, or commercial at or under $10,000)",
                         _d(cs["revised_ms_tax"]), "calculated", None))
        notes.append("Revised contract = original contract + approved change orders, plus Mississippi contractor's tax "
                     "(x1.0362694 on commercial contracts over $10,000 only).")
    return {"rows": rows, "excluded": [], "cell_value": value, "notes": notes}


def _ledger_drill(session, p, cid, job, metric, code) -> dict:
    if not p.can("accounting.manage"):
        raise PermissionError(f"Your role ({p.role}) is not allowed to open accounting numbers")
    data = acct._collect(session, cid, job)
    led = acct.job_ledger(session, cid, job.id)
    div = next((d for d in led["divisions"] if d["csi_code"] == code), None) if code else None
    s = led["summary"]

    def val(key_div, key_sum):
        return (div[key_div] if div else 0.0) if code else s[key_sum]
    typ = {"receipt": ("receipt", "Receipt"), "vendor_bill": ("receipt", "Vendor bill"), "sub_pay_app": ("draw", "Sub pay app"),
           "labor": ("timesheet", "Timesheet"), "subcontract": ("subcontract", "Subcontract"),
           "commitment": ("commitment", "PO / subcontract"), "manual_entry": ("cost_entry", "Cost entry"),
           "change_order": ("change_order", "Change order")}

    def items(bucket, sign=1, group=None):
        out = []
        for i in data["items"]:
            if i["bucket"] != bucket or (code and i["csi_division"] != code):
                continue
            t, lab = typ[i["source"]]
            r = _row(t, i["ref_id"], lab, i["date"] and _parse(i["date"]), i["vendor_or_worker"], i["description"],
                     _d(i["amount"]) * sign, i["status"], i["csi_division"], group)
            out.append(r)
        return out

    def budget(group=None):
        out = _budget_rows(session, cid, job, code, 1, group)
        out += [r for r in items("budget", 1, group)]
        return out
    notes = ["Matches the Accounting screen: approved receipts and bills, approved or paid sub pay apps (gross), approved labor"
             " (with payroll burden if set), and your own cost entries. Flagged items are not counted."]
    if data["burden_pct"] > 0:
        notes.append(f"Labor rows include the {float(data['burden_pct']):g}% payroll burden set under Accounting.")
    if metric == "l_budget":
        rows, value = budget(), val("revised_budget", "revised_budget")
        notes = ["Budget lines (estimate import, JobTread, approved change-order adjustments) plus your own takeoff / budget entries."]
    elif metric == "l_actual":
        rows, value = items("actual"), val("actual", "actual")
    elif metric == "l_pending":
        rows, value = items("pending"), val("pending", "pending")
    elif metric == "l_committed":
        rows, value = items("committed"), val("committed", "committed")
        notes = ["Subcontracts, POs and subcontract commitments that are open or closed (void and draft are not counted)."]
    else:  # l_remaining
        rows = budget("Budget") + items("actual", -1, "Actual cost (subtracted)")
        value = val("remaining", "remaining_budget")
        notes = ["Budget lines are added; actual costs are subtracted."]
    return {"rows": rows, "excluded": [], "cell_value": value, "notes": notes}


def _parse(s):
    from datetime import date
    return date.fromisoformat(s)


def _billing_drill(session, p, cid, job, metric, code) -> dict:
    if not p.can("accounting.manage"):
        raise PermissionError(f"Your role ({p.role}) is not allowed to open accounting numbers")
    if code:
        raise ValidationError("Billing is job-level")
    wip = acct.job_wip(session, cid, job.id)
    rows = []
    for inv in session.scalars(select(m.CustomerInvoice).where(m.CustomerInvoice.company_id == cid, m.CustomerInvoice.job_id == job.id,
                                                              m.CustomerInvoice.status.in_(("sent", "paid")))
                               .order_by(m.CustomerInvoice.draw_number, m.CustomerInvoice.id)):
        if metric == "collected" and inv.status != "paid":
            continue
        amt = {"billed": inv.gross_amount, "retainage_receivable": inv.retainage_amount, "collected": inv.net_amount}[metric]
        rows.append(_row("customer_invoice", inv.id, "Owner invoice", inv.issued_date or inv.created_at, job.client_name or "Owner",
                         f"Invoice {inv.invoice_number or ''} - draw #{inv.draw_number}".strip(), _d(amt), inv.status, None))
    value = {"billed": wip["billed_to_date"], "retainage_receivable": wip["retainage_receivable"],
             "collected": wip["collected_to_date"]}[metric]
    note = {"billed": "Owner progress invoices that are sent or paid (gross, before retainage).",
            "retainage_receivable": "Retainage withheld by the owner on sent or paid invoices.",
            "collected": "Net amount of paid owner invoices."}[metric]
    return {"rows": rows, "excluded": [], "cell_value": value, "notes": [note]}


def drilldown(session: Session, company_id: int, job_id: int, p: Principal, metric: str, csi_code: Optional[str] = None) -> dict:
    if metric not in METRICS:
        raise ValidationError("metric must be one of: " + ", ".join(METRICS))
    basis, title, kind = METRICS[metric]
    code = (csi_code or "").strip() or None
    if code and not re.fullmatch(r"\d{2}", code):
        raise ValidationError("csi_code must be a two-digit division like 03")
    job = get_job(session, company_id, job_id)
    if basis == "costing":
        if not p.can("costing.full", "costing.budget"):
            raise PermissionError(f"Your role ({p.role}) can't see job costing")
        res = _costing_drill(session, p, company_id, job, metric, code)
    elif basis == "contract":
        res = _contract_drill(session, p, company_id, job, metric, code)
    elif basis == "ledger":
        res = _ledger_drill(session, p, company_id, job, metric, code)
    else:
        res = _billing_drill(session, p, company_id, job, metric, code)
    order: dict = {}
    for r in res["rows"]:
        order.setdefault(r["group"], len(order))
    rows = sorted(res["rows"], key=lambda r: (order[r["group"]], r["date"] or "9999", str(r["id"])))
    total = sum((r["_a"] for r in rows), ZERO)
    for r in rows + res["excluded"]:
        r.pop("_a", None)
    excl_total = sum((_d(r["amount"]) for r in res["excluded"]), ZERO)
    cell = res["cell_value"]
    if kind == "count":
        reconciled = cell is not None and len(rows) == int(cell)
    else:
        reconciled = cell is not None and abs(money(total) - money(cell)) < Decimal("0.005")
    return {"job": {"id": job.id, "job_number": job.job_number, "name": job.name}, "metric": metric, "title": title,
            "basis": basis, "value_kind": kind, "csi_code": code, "csi_title": ALL_CSI_TITLES.get(code, "") if code else None,
            "scope": f"{code} {ALL_CSI_TITLES.get(code, '')}".strip() if code else "Whole job",
            "rows": rows, "count": len(rows), "total": _f(total), "cell_value": cell, "reconciled": bool(reconciled),
            "excluded": res["excluded"], "excluded_total": _f(excl_total), "notes": res["notes"], "hours": res.get("hours")}


# ============================================================================= level 2
def _fld(label: str, value: Any, kind: str = "text") -> dict:
    return {"label": label, "value": value, "kind": kind}


def _ref(rtype, rid, label, d, who, desc, amount, status) -> dict:
    return {"type": rtype, "id": rid, "label": label, "date": _iso(d), "who": who or "", "description": desc or "",
            "amount": _f(amount), "status": status}


def _stored_att(sf: m.StoredFile, p: Principal, relation="attached") -> Optional[dict]:
    if sf.status not in ("stored",) or not p.can("accounting.manage"):
        return None
    return {"name": sf.name, "file_name": sf.name, "mime": sf.mime, "size": sf.size_bytes,
            "url": f"/v1/jobtread-files/{sf.id}/download", "relation": relation, "label": "Imported from JobTread"}


def record_detail(session: Session, company_id: int, job_id: int, p: Principal, rtype: str, rid: str) -> dict:
    job = get_job(session, company_id, job_id)
    cid = company_id
    docs = _Docs(session, cid, job.id)
    out: dict = {"type": rtype, "id": rid, "fields": [], "attachments": [], "related": [], "no_attachment": None, "title": "",
                 "csi_code": None}

    def need(*perms):
        if not p.can(*perms):
            raise PermissionError(f"Your role ({p.role}) is not allowed to open this record")

    def own(model, key):
        row = session.get(model, int(key))
        if row is None or row.company_id != cid or getattr(row, "job_id", job.id) != job.id:
            raise NotFoundError(f"{rtype} {rid} not found on this job")
        return row

    if rtype == "receipt":
        need("receipts.view_all")
        r = own(m.Receipt, rid)
        jt = (r.external_ref or "").startswith("jobtread:") or r.jobtread_document_id is not None
        out.update(title=f"{'Vendor bill' if jt else 'Receipt'} - {r.vendor}", csi_code=r.csi_code)
        out["fields"] = [_fld("Vendor", r.vendor), _fld("Date", _iso(r.receipt_date), "date"), _fld("Amount", _f(r.amount), "money"),
                         _fld("Status", r.status), _fld("CSI division", f"{r.csi_code} {ALL_CSI_TITLES.get(r.csi_code, '')}"),
                         _fld("Submitted by", r.submitted_by), _fld("Paid with", (r.payment_method or "").replace("_", " ")),
                         _fld("Description", r.description), _fld("Reviewed by", r.reviewed_by or r.approved_by),
                         _fld("Review note", r.review_note), _fld("Source", "JobTread vendor bill" if jt else "Field receipt capture"),
                         _fld("Paid date", _iso(r.paid_date), "date")]
        if (r.file_path or "").startswith("stored:"):
            sf = session.get(m.StoredFile, int(r.file_path.split(":", 1)[1] or 0))
            if sf is not None and sf.company_id == cid and sf.file_bytes is not None:
                out["attachments"].append({"name": sf.name or "Bill", "file_name": sf.name, "mime": sf.mime, "size": sf.size_bytes,
                                           "url": f"/v1/receipts/{r.id}/file", "relation": "attached", "label": "Vendor bill file"})
        elif r.file_path:
            path = receipt_file_path(r)
            if path is not None:
                out["attachments"].append({"name": path.name, "file_name": path.name,
                                           "mime": mimetypes.guess_type(path.name)[0] or "application/octet-stream",
                                           "size": path.stat().st_size, "url": f"/v1/receipts/{r.id}/file", "relation": "attached",
                                           "label": "Receipt / invoice photo or scan"})
            else:
                out["no_attachment"] = "A file is recorded for this receipt, but it is no longer on the server."
        if r.jobtread_document_id and not out["attachments"]:
            for sf in session.scalars(select(m.StoredFile).options(defer(m.StoredFile.file_bytes)).where(
                    m.StoredFile.company_id == cid, m.StoredFile.linked_external_id == r.jobtread_document_id)):
                a = _stored_att(sf, p)
                if a:
                    out["attachments"].append(a)
        if not out["attachments"] and not out["no_attachment"]:
            out["no_attachment"] = "No receipt photo or invoice file was attached to this record."
    elif rtype == "timesheet":
        need("labor_cost.view")
        e = own(m.TimesheetEntry, rid)
        out.update(title=f"Timesheet - {e.employee.name if e.employee else 'Crew'}", csi_code=e.csi_code)
        out["fields"] = [_fld("Employee", e.employee.name if e.employee else ""), _fld("Work date", _iso(e.work_date), "date"),
                         _fld("Regular hours", float(_d(e.regular_hours))), _fld("Overtime hours", float(_d(e.overtime_hours))),
                         _fld("Hourly rate", _f(e.hourly_rate_snapshot), "money"),
                         _fld("Overtime multiplier", float(_d(e.overtime_multiplier_snapshot))), _fld("Labor cost", _f(e.labor_cost), "money"),
                         _fld("Status", e.status), _fld("CSI division", f"{e.csi_code} {ALL_CSI_TITLES.get(e.csi_code, '')}"),
                         _fld("Notes", e.notes), _fld("Reviewed by", e.reviewed_by or e.approved_by), _fld("Review note", e.review_note)]
        if p.can("timeclock.view_all"):
            for pu in session.scalars(select(m.TimePunch).options(defer(m.TimePunch.clock_in_photo_bytes), defer(m.TimePunch.clock_out_photo_bytes))
                                      .where(m.TimePunch.company_id == cid, m.TimePunch.timesheet_id == e.id)):
                for side, mime_attr in (("in", pu.clock_in_photo_mime), ("out", pu.clock_out_photo_mime)):
                    have = session.scalar(select(func.length(m.TimePunch.clock_in_photo_bytes if side == "in" else m.TimePunch.clock_out_photo_bytes))
                                          .where(m.TimePunch.id == pu.id))
                    if have and mime_attr:
                        out["attachments"].append({"name": f"Clock-{side} photo", "file_name": f"clock-{side}.img", "mime": mime_attr,
                                                   "size": have, "url": f"/v1/timeclock/punches/{pu.id}/photo/{side}",
                                                   "relation": "attached", "label": f"Time clock {'in' if side == 'in' else 'out'} photo"})
        if not out["attachments"]:
            out["no_attachment"] = "Timesheets have no source document. This entry has no time clock photo."
    elif rtype in ("draw", "subcontract"):
        need("subs.view")
        if rtype == "draw":
            d = own(m.SubcontractorDraw, rid)
            s = d.subcontract
            name = s.subcontractor_name if s else "Subcontractor"
            out.update(title=f"Sub draw #{d.draw_number} - {name}", csi_code=d.csi_code)
            out["fields"] = [_fld("Subcontractor", name), _fld("Draw number", d.draw_number), _fld("Invoice date", _iso(d.invoice_date), "date"),
                             _fld("Gross amount", _f(d.gross_amount), "money"), _fld("Retainage held", _f(d.retainage_held), "money"),
                             _fld("Net payable", _f(d.net_payable), "money"), _fld("Status", d.status),
                             _fld("CSI division", f"{d.csi_code} {ALL_CSI_TITLES.get(d.csi_code, '')}"), _fld("Notes", d.notes),
                             _fld("Approved by", d.approved_by), _fld("Review note", d.review_note)]
            if s is not None:
                out["related"].append(_ref("subcontract", s.id, "Subcontract", s.created_at, s.subcontractor_name,
                                           s.trade_description, s.contract_amount, s.status))
            found = docs.for_party(name, ("invoice",)) or docs.for_party(name)
        else:
            s = own(m.Subcontract, rid)
            name = s.subcontractor_name
            billed = sum((_d(x.gross_amount) for x in session.scalars(select(m.SubcontractorDraw).where(
                m.SubcontractorDraw.subcontract_id == s.id, m.SubcontractorDraw.status.in_(("approved", "paid", "pending"))))), ZERO)
            out.update(title=f"Subcontract - {name}", csi_code=s.csi_code)
            out["fields"] = [_fld("Subcontractor", name), _fld("Trade / scope", s.trade_description),
                             _fld("Contract amount", _f(s.contract_amount), "money"), _fld("Billed so far (gross)", _f(billed), "money"),
                             _fld("Not yet billed", _f(max(_d(s.contract_amount) - billed, ZERO)), "money"),
                             _fld("Retainage %", float(_d(s.retainage_pct))), _fld("Status", s.status),
                             _fld("CSI division", f"{s.csi_code} {ALL_CSI_TITLES.get(s.csi_code, '')}"), _fld("Notes", s.notes)]
            for x in session.scalars(select(m.SubcontractorDraw).where(m.SubcontractorDraw.subcontract_id == s.id)
                                     .order_by(m.SubcontractorDraw.draw_number)):
                out["related"].append(_ref("draw", x.id, f"Sub draw #{x.draw_number}", x.invoice_date, name, "Draw gross", x.gross_amount, x.status))
            found = docs.for_party(name)
        if p.can("subs.view"):
            out["attachments"] += [_doc_attachment(x) for x in found[:12]]
        if not out["attachments"]:
            out["no_attachment"] = ("No subcontract agreement or invoice file is stored for this record, and the subcontractor has no "
                                    "matching upload on this job. Subcontractor Uploads (below the Budget vs Actual table) is where a "
                                    "sub's invoice, COI or W-9 shows up.")
        else:
            out["attachment_note"] = ("Subcontracts and draws have no attachment of their own. These are uploads this subcontractor "
                                      "made on this job, matched by name; they may not be tied to this exact record.")
    elif rtype == "commitment":
        need("accounting.manage")
        c = own(m.Commitment, rid)
        out.update(title=f"{'Subcontract' if c.kind == 'subcontract' else 'Purchase order'} {c.number} - {c.vendor_name}", csi_code=c.csi_division)
        revised = _d(c.original_amount) + _d(c.approved_co_amount)
        out["fields"] = [_fld("Vendor", c.vendor_name), _fld("Type", "Subcontract" if c.kind == "subcontract" else "Purchase order"),
                         _fld("Number", c.number), _fld("Description", c.description), _fld("Original amount", _f(c.original_amount), "money"),
                         _fld("Approved change orders", _f(c.approved_co_amount), "money"), _fld("Revised amount", _f(revised), "money"),
                         _fld("Billed to date", _f(c.billed_to_date), "money"), _fld("Paid to date", _f(c.paid_to_date), "money"),
                         _fld("Retainage held", _f(c.retainage_held), "money"), _fld("Status", c.status),
                         _fld("Issued", _iso(c.issued_date), "date"), _fld("CSI division", f"{c.csi_division} {ALL_CSI_TITLES.get(c.csi_division, '')}"),
                         _fld("Notes", c.notes)]
        if p.can("subs.view"):
            out["attachments"] += [_doc_attachment(x) for x in docs.for_party(c.vendor_name)[:12]]
        if out["attachments"]:
            out["attachment_note"] = ("Purchase orders and subcontracts have no attachment of their own. These are uploads from a "
                                      "subcontractor with a matching name on this job; they may not be tied to this exact record.")
        else:
            out["no_attachment"] = "No purchase order or subcontract document is stored for this record."
    elif rtype == "change_order":
        need("change_orders.view", "costing.full")
        co = own(m.ChangeOrder, rid)
        out.update(title=f"Change order {co.co_number} - {co.title}", csi_code=co.csi_code)
        f = [_fld("Number", co.co_number), _fld("Title", co.title), _fld("Description", co.description), _fld("Status", co.status),
             _fld("CSI division", f"{co.csi_code} {ALL_CSI_TITLES.get(co.csi_code or '', '')}" if co.csi_code else ""),
             _fld("Cost budget adjustment", _f(co.budget_adjustment), "money")]
        if p.can("costing.full"):
            f[5:5] = [_fld("Contract change (pre-tax)", _f(co.pre_tax_amount), "money"), _fld("MS contractor's tax", _f(co.ms_contractors_tax), "money"),
                      _fld("Total with tax", _f(co.total_amount), "money")]
        f += [_fld("Created by", co.created_by), _fld("Approved by", co.approved_by), _fld("Approved", _iso(co.approved_at), "date"),
              _fld("Review note", co.review_note)]
        out["fields"] = f
        if co.budget_line_id:
            ln = session.get(m.JobBudgetLine, co.budget_line_id)
            if ln is not None and ln.company_id == cid:
                out["related"].append(_ref("budget_line", ln.id, "Budget line", ln.created_at, "Change order", ln.description, ln.budget_amount, "change order"))
        out["no_attachment"] = "Contractor Ops does not store a change order document (signed CO) with this record yet."
    elif rtype == "budget_line":
        need("costing.full", "costing.budget")
        ln = own(m.JobBudgetLine, rid)
        out.update(title=f"Budget line - {ln.description or ln.csi_code}", csi_code=ln.csi_code)
        out["fields"] = [_fld("Description", ln.description), _fld("CSI division", f"{ln.csi_code} {ALL_CSI_TITLES.get(ln.csi_code, '')}"),
                         _fld("Budget amount", _f(ln.budget_amount), "money"), _fld("Source", SOURCE_LABEL.get(ln.source, ln.source)),
                         _fld("Added", _iso(ln.created_at), "date")]
        co = session.scalar(select(m.ChangeOrder).where(m.ChangeOrder.company_id == cid, m.ChangeOrder.budget_line_id == ln.id))
        if co is not None and p.can("change_orders.view", "costing.full"):
            out["related"].append(_ref("change_order", co.id, "Change order", co.approved_at or co.created_at, co.created_by,
                                       f"{co.co_number} {co.title}", co.budget_adjustment, co.status))
        elif co is not None:
            out["fields"].append(_fld("Change order", f"{co.co_number} {co.title}"))
        out["no_attachment"] = "Budget lines are numbers from the estimate, not documents, so there is no file to show."
    elif rtype == "cost_entry":
        need("accounting.manage")
        e = own(m.CostCodeEntry, rid)
        out.update(title=f"Cost entry - {e.description}", csi_code=e.division_code)
        out["fields"] = [_fld("Description", e.description), _fld("Kind", "Budget / takeoff line" if e.entry_kind == "budget" else "Actual cost"),
                         _fld("Quantity", f"{e.quantity:g} {e.unit}"), _fld("Unit cost", float(e.unit_cost or 0), "money"),
                         _fld("Total", _f(e.total_cost), "money"), _fld("Vendor", e.vendor_name), _fld("Invoice / receipt number", e.invoice_number),
                         _fld("Date", _iso(e.entry_date), "date"), _fld("Cost type", e.cost_type), _fld("Notes", e.notes),
                         _fld("Entered by", e.created_by)]
        out["no_attachment"] = "Cost entries are typed in by hand and have no file attached. Only the invoice number is recorded."
    elif rtype == "customer_invoice":
        need("accounting.manage")
        inv = own(m.CustomerInvoice, rid)
        out.update(title=f"Owner invoice {inv.invoice_number or ''} - draw #{inv.draw_number}".strip())
        out["fields"] = [_fld("Invoice number", inv.invoice_number), _fld("Draw number", inv.draw_number),
                         _fld("Period", f"{_iso(inv.period_start) or ''} to {_iso(inv.period_end) or ''}"), _fld("Gross billed", _f(inv.gross_amount), "money"),
                         _fld("Retainage withheld", _f(inv.retainage_amount), "money"), _fld("Net due", _f(inv.net_amount), "money"),
                         _fld("Status", inv.status), _fld("Issued", _iso(inv.issued_date), "date"), _fld("Due", _iso(inv.due_date), "date"),
                         _fld("Paid", _iso(inv.paid_date), "date"), _fld("Notes", inv.notes)]
        for sf in session.scalars(select(m.StoredFile).options(defer(m.StoredFile.file_bytes)).where(
                m.StoredFile.company_id == cid, m.StoredFile.invoice_id == inv.id)):
            a = _stored_att(sf, p)
            if a:
                out["attachments"].append(a)
        if not out["attachments"]:
            out["no_attachment"] = "No invoice file is stored for this owner invoice."
    elif rtype in ("contract_original", "tax"):
        need("costing.full")
        cs = contract_summary(session, job)
        out.update(title="Original contract" if rtype == "contract_original" else "Mississippi contractor's tax")
        out["fields"] = [_fld("Job", f"{job.job_number} {job.name}"), _fld("Client", job.client_name), _fld("Project type", job.project_type),
                         _fld("Original contract (pre-tax)", cs["original_pre_tax"], "money"),
                         _fld("Approved change orders (pre-tax)", cs["approved_co_pre_tax"], "money"),
                         _fld("Revised contract (pre-tax)", cs["revised_pre_tax"], "money"),
                         _fld("Contractor's tax on revised contract", cs["revised_ms_tax"], "money"),
                         _fld("Revised contract with tax", cs["revised_total"], "money"),
                         _fld("Tax rule", "Commercial contracts over $10,000: pre-tax total x 1.0362694. Residential or $10,000 and under: no tax.")]
        out["no_attachment"] = "No signed contract file is stored with the job."
    elif rtype == "unbilled":
        need("subs.view")
        cost = job_costing(session, cid, job.id)
        d = next((x for x in cost["divisions"] if x["csi_code"] == str(rid)), None)
        if d is None:
            raise NotFoundError("Division not found")
        out.update(title=f"Unbilled subcontract commitments - {d['label']}", csi_code=d["csi_code"])
        out["fields"] = [_fld("CSI division", d["label"]), _fld("Committed to subcontractors", d["sub_committed"], "money"),
                         _fld("Billed so far (gross draws)", d["actual_subs"]["total"], "money"),
                         _fld("Not yet billed", d["sub_unbilled"], "money"),
                         _fld("How it works", "Projected cost adds the part of each division's subcontract commitments that has not been billed yet.")]
        for s in session.scalars(select(m.Subcontract).where(m.Subcontract.company_id == cid, m.Subcontract.job_id == job.id,
                                                             m.Subcontract.csi_code == d["csi_code"])):
            out["related"].append(_ref("subcontract", s.id, "Subcontract", s.created_at, s.subcontractor_name, s.trade_description,
                                       s.contract_amount, s.status))
        out["no_attachment"] = "This is a calculated amount, not a document. Open the subcontracts below for their files."
    else:
        raise ValidationError("Unknown record type")
    out["fields"] = [f for f in out["fields"] if f["value"] not in (None, "", " to ")]
    return out
