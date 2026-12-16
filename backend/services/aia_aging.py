"""Phase 19 (v8.4.0): AIA G702 / G703 pay apps, AP / AR aging, 30-60-90 cash-flow forecast and payroll labor burden.

- Labor burden settings (FICA, FUTA/SUTA, workers' comp, GL insurance, benefits). 0% by default; when set, the Job
  Cost Ledger and WIP load approved / pending labor by (1 + total / 100) - see accounting.labor_burden_pct.
- AP aging: open on-account / reimbursable receipts and JobTread vendor bills (approved, no paid date) + sub pay apps
  not yet paid (pending / approved), net of retainage. Retainage payable (draws + PO / subcontract commitments) is
  listed separately - it is due at completion, not on an invoice date.
- AR aging: sent (unpaid) customer progress invoices + submitted / approved AIA pay apps (current payment due).
  Retainage receivable by job (invoice retainage + the latest AIA application's retainage to date).
- Buckets by days past due (due date, else invoice / period date + 30): current, 1-30, 31-60, 61-90, 90+.
- Cash-flow forecast: open AR (inflow) vs open AP (outflow) by due window (past-due counts in the next 30 days).
- AIA G702 / G703: SOV seeded from the job's CSI budgets (scaled to the contract sum, plus the Mississippi contractor's
  tax line on taxable commercial work) or carried forward from the prior application (column D = prior G), full G702
  line 1-9 math and a branded 2-page Calhoun & Co PDF.
"""
from __future__ import annotations

import io
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal
from typing import Any, Optional

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import models as m
from .csi import ALL_CSI_TITLES
from .operations import ConflictError, NotFoundError, ValidationError, audit, contract_summary, get_job, normalize_csi_code
from .tax import money

ZERO = Decimal("0")
BURDEN_FIELDS = ("fica_pct", "futa_suta_pct", "workers_comp_pct", "gl_insurance_pct", "benefits_pct")
BURDEN_LABELS = {"fica_pct": "FICA (Social Security + Medicare)", "futa_suta_pct": "FUTA / SUTA (unemployment)",
                 "workers_comp_pct": "Workers' Comp", "gl_insurance_pct": "General Liability Insurance",
                 "benefits_pct": "Benefits"}
BUCKETS = ("current", "d1_30", "d31_60", "d61_90", "d90_plus")
BUCKET_LABELS = {"current": "Current", "d1_30": "1-30", "d31_60": "31-60", "d61_90": "61-90", "d90_plus": "90+"}
WINDOWS = ("next_30", "days_31_60", "days_61_90")
AP_RECEIPT_METHODS = ("vendor_account", "personal_reimbursable")
HEADER_FIELDS = ("period_to", "status", "owner_name", "architect_name", "contract_date", "original_contract_sum",
                 "net_change_orders", "retainage_work_pct", "retainage_stored_pct", "less_previous_certificates", "notes")
LINE_FIELDS = ("csi_division", "description", "scheduled_value", "work_previous", "work_this_period", "materials_stored",
               "retainage_pct", "sort_order")


def _d(v: Any) -> Decimal:
    return v if isinstance(v, Decimal) else Decimal(str(v or 0))


def _m(v: Any) -> Decimal:
    return money(_d(v))


def _f(v: Any) -> float:
    return float(money(_d(v)))


def _iso(v) -> Optional[str]:
    return v.isoformat() if v else None


def _parse_date(v: Any, field: str, required: bool = False) -> Optional[str]:
    if v in (None, ""):
        if required:
            raise ValidationError(f"{field} is required (YYYY-MM-DD)")
        return None
    if isinstance(v, date):
        return v.isoformat()
    try:
        return date.fromisoformat(str(v)[:10]).isoformat()
    except ValueError as exc:
        raise ValidationError(f"{field} must be a date (YYYY-MM-DD)") from exc


def _as_of(v: Any) -> date:
    if v in (None, ""):
        return date.today()
    return v if isinstance(v, date) else date.fromisoformat(_parse_date(v, "as_of"))


def _num(v: Any, field: str, lo: Optional[float] = None, hi: Optional[float] = None) -> float:
    try:
        x = float(str(v).replace("$", "").replace(",", "").strip())
    except (TypeError, ValueError) as exc:
        raise ValidationError(f"{field} must be a number") from exc
    if x != x or x in (float("inf"), float("-inf")):
        raise ValidationError(f"{field} must be a number")
    if lo is not None and x < lo:
        raise ValidationError(f"{field} must be at least {lo:g}")
    if hi is not None and x > hi:
        raise ValidationError(f"{field} must be at most {hi:g}")
    return x


# ============================================================================= labor burden
def get_burden(session: Session, company_id: int) -> m.LaborBurdenSettings:
    s = session.scalar(select(m.LaborBurdenSettings).where(m.LaborBurdenSettings.company_id == company_id))
    if s is None:
        s = m.LaborBurdenSettings(company_id=company_id, **{f: 0.0 for f in BURDEN_FIELDS})
        session.add(s)
        session.flush()
    return s


def burden_json(s: m.LaborBurdenSettings) -> dict:
    out = {f: round(float(getattr(s, f) or 0), 3) for f in BURDEN_FIELDS}
    out.update(company_id=s.company_id, total_burden_pct=s.total_burden_pct,
               multiplier=round(1 + s.total_burden_pct / 100, 6), labels=BURDEN_LABELS, updated_at=_iso(s.updated_at),
               note="Applied to approved and pending field labor in the Job Cost Ledger and WIP: loaded labor = base "
                    "labor x (1 + total burden % / 100). 0% = raw timesheet labor.")
    return out


def update_burden(session: Session, company_id: int, data: dict, actor: str = "Office", channel: str = "api") -> m.LaborBurdenSettings:
    s = get_burden(session, company_id)
    changed = {}
    for k, v in data.items():
        if k not in BURDEN_FIELDS or v is None:
            continue
        v = round(_num(v, k, 0, 100), 3)
        if float(getattr(s, k) or 0) != v:
            changed[k] = {"from": getattr(s, k), "to": v}
            setattr(s, k, v)
    if s.total_burden_pct > 200:
        raise ValidationError("total burden must be 200% or less")
    session.flush()
    if changed:
        audit(session, company_id, "labor_burden.update", "labor_burden_settings", s.id, actor, channel,
              {**changed, "total_burden_pct": s.total_burden_pct})
    return s


# ============================================================================= aging helpers
def bucket_for(days_past_due: int) -> str:
    if days_past_due <= 0:
        return "current"
    if days_past_due <= 30:
        return "d1_30"
    if days_past_due <= 60:
        return "d31_60"
    if days_past_due <= 90:
        return "d61_90"
    return "d90_plus"


def _empty() -> dict:
    return {b: ZERO for b in BUCKETS}


def _row(kind: str, ref_id: int, party: str, job: Optional[m.Job], doc: str, doc_date: Optional[date], due: date,
         amount: Decimal, as_of: date, extra: Optional[dict] = None) -> dict:
    dpd = (as_of - due).days
    r = {"kind": kind, "ref_id": ref_id, "party": party or "-", "job_id": job.id if job else None,
         "job_number": job.job_number if job else "", "job_name": job.name if job else "", "document": doc,
         "document_date": _iso(doc_date), "due_date": due.isoformat(), "days_past_due": max(dpd, 0),
         "days_until_due": max(-dpd, 0), "bucket": bucket_for(dpd), "amount": _f(amount)}
    if extra:
        r.update(extra)
    return r


def _summarize(rows: list[dict], key: str, label_key: str, retainage: dict[Any, dict]) -> dict:
    groups: dict[Any, dict] = {}
    T = _empty()
    for r in rows:
        g = groups.setdefault(r[key], {key: r[key], label_key: r.get(label_key) or "", **_empty(), "count": 0})
        g[r["bucket"]] += _d(r["amount"])
        g["count"] += 1
        T[r["bucket"]] += _d(r["amount"])
    for k, ret in retainage.items():
        groups.setdefault(k, {key: k, label_key: ret.get("label", ""), **_empty(), "count": 0})
    out = []
    for k, g in groups.items():
        ret = _d(retainage.get(k, {}).get("amount", 0))
        tot = sum((g[b] for b in BUCKETS), ZERO)
        out.append({**{kk: (_f(v) if kk in BUCKETS else v) for kk, v in g.items()}, "total": _f(tot), "retainage": _f(ret),
                    "total_with_retainage": _f(tot + ret)})
    out.sort(key=lambda x: (-x["total_with_retainage"], str(x[label_key]).lower()))
    ret_total = sum((_d(v.get("amount", 0)) for v in retainage.values()), ZERO)
    open_total = sum(T.values(), ZERO)
    totals = {**{b: _f(T[b]) for b in BUCKETS}, "total": _f(open_total), "retainage": _f(ret_total),
              "total_with_retainage": _f(open_total + ret_total),
              "past_due": _f(open_total - T["current"]), "count": len(rows)}
    return {"summary": out, "totals": totals}


def _jobs(session: Session, company_id: int) -> dict[int, m.Job]:
    return {j.id: j for j in session.scalars(select(m.Job).where(m.Job.company_id == company_id))}


# ============================================================================= AP aging
def ap_items(session: Session, company_id: int, as_of: date) -> tuple[list[dict], dict[str, dict]]:
    jobs = _jobs(session, company_id)
    rows: list[dict] = []
    from .payables import applied_map                  # Phase 29: partial vendor payments reduce what is still owed
    applied = applied_map(session, company_id)
    for r in session.scalars(select(m.Receipt).where(m.Receipt.company_id == company_id, m.Receipt.status == "approved",
                                                     m.Receipt.paid_date.is_(None)).order_by(m.Receipt.receipt_date, m.Receipt.id)):
        jt = (r.external_ref or "").startswith("jobtread:") or r.jobtread_document_id is not None
        if r.payment_method not in AP_RECEIPT_METHODS and not jt:
            continue                                    # company card / cash / check = already paid at purchase
        reimb = r.payment_method == "personal_reimbursable"
        party = f"{r.submitted_by or 'Employee'} (Reimbursable)" if reimb else r.vendor
        rows.append(_row("vendor_bill" if jt else ("reimbursement" if reimb else "receipt"), r.id, party, jobs.get(r.job_id),
                         ("JobTread vendor bill" if jt else ("Reimbursable receipt" if reimb else "On-account receipt"))
                         + (f" - {r.description}" if r.description else ""), r.receipt_date, r.due_date or (r.receipt_date + timedelta(days=30)),
                         _d(r.amount) - applied.get(("receipt", r.id), ZERO), as_of, {"csi_division": r.csi_code}))
    subs = {s.id: s for s in session.scalars(select(m.Subcontract).where(m.Subcontract.company_id == company_id))}
    retainage: dict[str, dict] = defaultdict(lambda: {"amount": ZERO})
    for d in session.scalars(select(m.SubcontractorDraw).where(m.SubcontractorDraw.company_id == company_id)
                             .order_by(m.SubcontractorDraw.invoice_date, m.SubcontractorDraw.id)):
        if d.status in ("rejected", "flagged"):
            continue
        sub = subs.get(d.subcontract_id)
        name = sub.subcontractor_name if sub else "Subcontractor"
        if d.status in ("approved", "paid") and _d(d.retainage_held) > 0:
            retainage[name]["amount"] += _d(d.retainage_held)
            retainage[name]["label"] = name
        if d.status == "paid":
            continue
        rows.append(_row("sub_draw", d.id, name, jobs.get(d.job_id), f"Sub pay app #{d.draw_number} ({d.status}) - net of "
                         f"{_f(d.retainage_held):,.2f} retainage", d.invoice_date, d.invoice_date + timedelta(days=30),
                         _d(d.net_payable) - applied.get(("draw", d.id), ZERO), as_of, {"status": d.status, "csi_division": d.csi_code,
                                                    "gross_amount": _f(d.gross_amount), "retainage_held": _f(d.retainage_held)}))
    for c in session.scalars(select(m.Commitment).where(m.Commitment.company_id == company_id,
                                                        m.Commitment.status.in_(("open", "closed")))):
        if _d(c.retainage_held) > 0:
            name = c.vendor_name or "Vendor"
            retainage[name]["amount"] += _d(c.retainage_held)
            retainage[name]["label"] = name
    return rows, dict(retainage)


def ap_aging(session: Session, company_id: int, as_of: Any = None) -> dict:
    ref = _as_of(as_of)
    rows, ret = ap_items(session, company_id, ref)
    for r in rows:
        r["vendor"] = r["party"]
    s = _summarize(rows, "vendor", "vendor", ret)
    return {"as_of": ref.isoformat(), "kind": "ap", "items": rows, "vendors": s["summary"], "totals": s["totals"],
            "buckets": [{"key": b, "label": BUCKET_LABELS[b]} for b in BUCKETS],
            "method": "Open payables: approved on-account / reimbursable receipts and JobTread vendor bills with no paid "
                      "date, plus sub pay apps not yet paid (net of retainage). Aged by days past due (the bill's due date when "
                      "entered, otherwise invoice date + 30 days). Retainage payable (approved draws + open commitments) is due at completion and shown "
                      "separately."}


# ============================================================================= AR aging
def _paid_by(session, company_id, invoice_id, as_of):
    """v8.55.0: partial payments / deposits received on or before as_of reduce the open balance."""
    from . import ar_payments
    return ar_payments.paid_total(session, company_id, invoice_id, as_of)


def ar_items(session: Session, company_id: int, as_of: date) -> tuple[list[dict], dict[int, dict]]:
    jobs = _jobs(session, company_id)
    rows: list[dict] = []
    retainage: dict[int, dict] = defaultdict(lambda: {"amount": ZERO})
    for inv in session.scalars(select(m.CustomerInvoice).where(m.CustomerInvoice.company_id == company_id)
                               .order_by(m.CustomerInvoice.id)):
        if inv.status in ("void", "draft"):
            continue
        job = jobs.get(inv.job_id)
        if _d(inv.retainage_amount) > 0:
            retainage[inv.job_id]["amount"] += _d(inv.retainage_amount)
            retainage[inv.job_id]["label"] = f"{job.job_number} {job.name}" if job else ""
        if inv.status == "paid":
            continue
        doc_date = inv.issued_date or inv.period_end or (inv.created_at.date() if inv.created_at else as_of)
        due = inv.due_date or (doc_date + timedelta(days=30))
        rows.append(_row("invoice", inv.id, (job.client_name if job else "") or "Owner", job,
                         f"Invoice {inv.invoice_number or inv.id} (draw #{inv.draw_number})", doc_date, due,
                         _d(inv.net_amount) - _paid_by(session, company_id, inv.id, as_of), as_of, {"gross_amount": _f(inv.gross_amount),
                                                     "retainage_amount": _f(inv.retainage_amount), "status": inv.status}))
    apps = list(session.scalars(select(m.AiaPayApp).where(m.AiaPayApp.company_id == company_id)
                                .order_by(m.AiaPayApp.job_id, m.AiaPayApp.application_number)))
    latest_ret: dict[int, Decimal] = {}
    for a in apps:
        if a.status == "draft":
            continue
        g = g702(session, a)
        latest_ret[a.job_id] = _d(g["total_retainage"])          # cumulative; the latest non-draft app wins
        if a.status not in ("submitted", "approved"):
            continue
        job = jobs.get(a.job_id)
        pdate = date.fromisoformat(a.period_to)
        rows.append(_row("aia_pay_app", a.id, a.owner_name or (job.client_name if job else "") or "Owner", job,
                         f"AIA Application #{a.application_number} ({a.status})", pdate, pdate + timedelta(days=30),
                         _d(g["current_payment_due"]), as_of, {"status": a.status, "application_number": a.application_number}))
    for jid, amt in latest_ret.items():
        if amt > 0:
            job = jobs.get(jid)
            retainage[jid]["amount"] += amt
            retainage[jid]["label"] = f"{job.job_number} {job.name}" if job else ""
    return rows, dict(retainage)


def ar_aging(session: Session, company_id: int, as_of: Any = None) -> dict:
    ref = _as_of(as_of)
    rows, ret = ar_items(session, company_id, ref)
    for r in rows:
        r["job_label"] = f"{r['job_number']} {r['job_name']}".strip()
    s = _summarize(rows, "job_id", "job_label", ret)
    return {"as_of": ref.isoformat(), "kind": "ar", "items": rows, "jobs": s["summary"], "totals": s["totals"],
            "buckets": [{"key": b, "label": BUCKET_LABELS[b]} for b in BUCKETS],
            "method": "Open receivables: sent (unpaid) progress invoices at net due + submitted / approved AIA pay apps "
                      "at current payment due. Aged by days past due (due date, else invoice / period date + 30 days). "
                      "Retainage receivable (invoice retainage + latest AIA application retainage) shown separately."}


# ============================================================================= cash flow
def _window(due: date, as_of: date) -> Optional[str]:
    days = (due - as_of).days
    if days <= 30:
        return "next_30"                                 # past due counts as expected in the next 30 days
    if days <= 60:
        return "days_31_60"
    if days <= 90:
        return "days_61_90"
    return None


def cashflow(session: Session, company_id: int, as_of: Any = None) -> dict:
    ref = _as_of(as_of)
    ar, ar_ret = ar_items(session, company_id, ref)
    ap, ap_ret = ap_items(session, company_id, ref)
    W = {w: {"inflow": ZERO, "outflow": ZERO, "inflow_count": 0, "outflow_count": 0} for w in WINDOWS}
    later = {"inflow": ZERO, "outflow": ZERO}
    for rows, side in ((ar, "inflow"), (ap, "outflow")):
        for r in rows:
            w = _window(date.fromisoformat(r["due_date"]), ref)
            if w is None:
                later[side] += _d(r["amount"])
                continue
            W[w][side] += _d(r["amount"])
            W[w][side + "_count"] += 1
    labels = {"next_30": "Next 30 days (incl. past due)", "days_31_60": "31-60 days", "days_61_90": "61-90 days"}
    out = {}
    run = ZERO
    for w in WINDOWS:
        net = W[w]["inflow"] - W[w]["outflow"]
        run += net
        out[w] = {"label": labels[w], "inflow": _f(W[w]["inflow"]), "outflow": _f(W[w]["outflow"]), "net": _f(net),
                  "cumulative_net": _f(run), "inflow_count": W[w]["inflow_count"], "outflow_count": W[w]["outflow_count"]}
    ti = sum((W[w]["inflow"] for w in WINDOWS), ZERO)
    to = sum((W[w]["outflow"] for w in WINDOWS), ZERO)
    out["total_90"] = {"label": "Total 90 days", "inflow": _f(ti), "outflow": _f(to), "net": _f(ti - to),
                       "inflow_count": sum(W[w]["inflow_count"] for w in WINDOWS),
                       "outflow_count": sum(W[w]["outflow_count"] for w in WINDOWS)}
    return {"as_of": ref.isoformat(), "windows": out,
            "beyond_90": {"inflow": _f(later["inflow"]), "outflow": _f(later["outflow"])},
            "retainage_receivable": _f(sum((_d(v["amount"]) for v in ar_ret.values()), ZERO)),
            "retainage_payable": _f(sum((_d(v["amount"]) for v in ap_ret.values()), ZERO)),
            "method": "Inflows = open AR (sent invoices + submitted / approved AIA pay apps); outflows = open AP "
                      "(on-account bills + unpaid sub pay apps), placed by due date. Past-due items fall in the next 30 "
                      "days. Retainage is excluded (released at completion) and shown for reference."}


def kpis(session: Session, company_id: int, as_of: Any = None) -> dict:
    ar, ap, cf = ar_aging(session, company_id, as_of), ap_aging(session, company_id, as_of), cashflow(session, company_id, as_of)
    b = session.scalar(select(m.LaborBurdenSettings).where(m.LaborBurdenSettings.company_id == company_id))
    return {"as_of": cf["as_of"], "open_ar": ar["totals"]["total"], "open_ar_with_retainage": ar["totals"]["total_with_retainage"],
            "open_ap": ap["totals"]["total"], "open_ap_with_retainage": ap["totals"]["total_with_retainage"],
            "ar_past_due": ar["totals"]["past_due"], "ap_past_due": ap["totals"]["past_due"],
            "net_90_day_cash_flow": cf["windows"]["total_90"]["net"],
            "labor_burden_pct": b.total_burden_pct if b is not None else 0.0}


def mark_receipt_paid(session: Session, company_id: int, receipt_id: int, paid_date: Any = None, actor: str = "Office",
                      channel: str = "api") -> dict:
    r = session.get(m.Receipt, int(receipt_id))
    if r is None or r.company_id != company_id:
        raise NotFoundError(f"Receipt {receipt_id} not found")
    pd = _parse_date(paid_date, "paid_date") if paid_date is not None else date.today().isoformat()
    r.paid_date = date.fromisoformat(pd) if pd else None
    session.flush()
    audit(session, company_id, "receipt.paid" if pd else "receipt.unpaid", "receipt", r.id, actor, channel,
          {"paid_date": pd, "vendor": r.vendor, "amount": float(r.amount)})
    return {"id": r.id, "vendor": r.vendor, "amount": float(r.amount), "paid_date": pd}


# ============================================================================= AIA G702 / G703
def get_pay_app(session: Session, company_id: int, pay_app_id: int) -> m.AiaPayApp:
    a = session.get(m.AiaPayApp, int(pay_app_id))
    if a is None or a.company_id != company_id:
        raise NotFoundError(f"AIA pay application {pay_app_id} not found")
    return a


def _lines(session: Session, pay_app_id: int) -> list[m.AiaPayAppLine]:
    return list(session.scalars(select(m.AiaPayAppLine).where(m.AiaPayAppLine.pay_app_id == pay_app_id)
                                .order_by(m.AiaPayAppLine.sort_order, m.AiaPayAppLine.id)))


def _prior(session: Session, a: m.AiaPayApp) -> Optional[m.AiaPayApp]:
    return session.scalar(select(m.AiaPayApp).where(m.AiaPayApp.job_id == a.job_id,
                                                    m.AiaPayApp.application_number < a.application_number)
                          .order_by(m.AiaPayApp.application_number.desc()).limit(1))


def line_math(ln: m.AiaPayAppLine, a: m.AiaPayApp) -> dict:
    sv, prev, this, stored = _m(ln.scheduled_value), _m(ln.work_previous), _m(ln.work_this_period), _m(ln.materials_stored)
    work_pct = _d(ln.retainage_pct if ln.retainage_pct is not None else a.retainage_work_pct)
    total = prev + this + stored
    ret_work = money((prev + this) * work_pct / 100)
    ret_stored = money(stored * _d(a.retainage_stored_pct) / 100)
    pct = float((total / sv * 100).quantize(Decimal("0.01"))) if sv > 0 else (100.0 if total > 0 else 0.0)
    return {"id": ln.id, "csi_division": ln.csi_division, "csi_title": ALL_CSI_TITLES.get(ln.csi_division, ""),
            "description": ln.description, "scheduled_value": _f(sv), "work_previous": _f(prev),
            "work_this_period": _f(this), "materials_stored": _f(stored), "total_completed_stored": _f(total),
            "percent_complete": pct, "balance_to_finish": _f(sv - total), "retainage_pct": ln.retainage_pct,
            "effective_retainage_pct": float(work_pct), "retainage_work": _f(ret_work), "retainage_stored": _f(ret_stored),
            "retainage": _f(ret_work + ret_stored), "sort_order": ln.sort_order, "over_billed": total > sv}


def g702(session: Session, a: m.AiaPayApp, lines: Optional[list[m.AiaPayAppLine]] = None) -> dict:
    lines = _lines(session, a.id) if lines is None else lines
    L = [line_math(ln, a) for ln in lines]
    S = defaultdict(lambda: ZERO)
    for x in L:
        for k in ("scheduled_value", "work_previous", "work_this_period", "materials_stored", "total_completed_stored",
                  "balance_to_finish", "retainage_work", "retainage_stored", "retainage"):
            S[k] += _d(x[k])
    orig, cos = _m(a.original_contract_sum), _m(a.net_change_orders)
    to_date = orig + cos
    completed = S["total_completed_stored"]
    ret = S["retainage_work"] + S["retainage_stored"]
    earned = completed - ret
    auto = a.less_previous_certificates is None
    if auto:
        p = _prior(session, a)
        less_prev = _d(g702(session, p)["total_earned_less_retainage"]) if p is not None else ZERO
    else:
        less_prev = _m(a.less_previous_certificates)
    due = earned - less_prev
    pct = float((completed / to_date * 100).quantize(Decimal("0.01"))) if to_date > 0 else 0.0
    return {"original_contract_sum": _f(orig), "net_change_orders": _f(cos), "contract_sum_to_date": _f(to_date),
            "total_completed_stored": _f(completed), "retainage_completed_work": _f(S["retainage_work"]),
            "retainage_stored_materials": _f(S["retainage_stored"]), "total_retainage": _f(ret),
            "total_earned_less_retainage": _f(earned), "less_previous_certificates": _f(less_prev),
            "less_previous_auto": auto, "current_payment_due": _f(due),
            "balance_to_finish_including_retainage": _f(to_date - earned), "percent_complete": pct,
            "sov_total": _f(S["scheduled_value"]), "sov_matches_contract": _m(S["scheduled_value"]) == to_date,
            "line_totals": {k: _f(S[k]) for k in ("scheduled_value", "work_previous", "work_this_period", "materials_stored",
                                                  "total_completed_stored", "balance_to_finish", "retainage")},
            "_lines": L}


def serialize(session: Session, a: m.AiaPayApp, detail: bool = True) -> dict:
    g = g702(session, a)
    L = g.pop("_lines")
    job = a.job
    out = {"id": a.id, "company_id": a.company_id, "job_id": a.job_id,
           "job_number": job.job_number if job else "", "job_name": job.name if job else "",
           "application_number": a.application_number, "period_to": a.period_to, "status": a.status,
           "owner_name": a.owner_name, "architect_name": a.architect_name, "contract_date": a.contract_date,
           "retainage_work_pct": a.retainage_work_pct, "retainage_stored_pct": a.retainage_stored_pct,
           "less_previous_certificates_override": a.less_previous_certificates, "notes": a.notes,
           "created_by": a.created_by, "created_at": _iso(a.created_at), "updated_at": _iso(a.updated_at),
           "g702": g, **{k: g[k] for k in ("original_contract_sum", "net_change_orders", "contract_sum_to_date",
                                            "total_completed_stored", "total_retainage", "total_earned_less_retainage",
                                            "less_previous_certificates", "current_payment_due",
                                            "balance_to_finish_including_retainage", "percent_complete")},
           "line_count": len(L)}
    if detail:
        out["lines"] = L
        out["change_orders"] = change_order_summary(session, a)
    return out


def change_order_summary(session: Session, a: m.AiaPayApp) -> dict:
    """G702 change order box: approved COs before this period vs. approved this period (by approval date)."""
    prev_add = prev_ded = this_add = this_ded = ZERO
    p = _prior(session, a)
    cutoff = date.fromisoformat(p.period_to) if p is not None else None
    for co in session.scalars(select(m.ChangeOrder).where(m.ChangeOrder.company_id == a.company_id,
                                                          m.ChangeOrder.job_id == a.job_id,
                                                          m.ChangeOrder.status == "approved")):
        amt = _d(co.total_amount) if _d(co.total_amount) != 0 else _d(co.pre_tax_amount)
        when = co.approved_at.date() if co.approved_at else None
        earlier = cutoff is not None and when is not None and when <= cutoff
        if amt >= 0:
            if earlier:
                prev_add += amt
            else:
                this_add += amt
        elif earlier:
            prev_ded += -amt
        else:
            this_ded += -amt
    add, ded = prev_add + this_add, prev_ded + this_ded
    return {"previous_additions": _f(prev_add), "previous_deductions": _f(prev_ded), "this_month_additions": _f(this_add),
            "this_month_deductions": _f(this_ded), "total_additions": _f(add), "total_deductions": _f(ded),
            "net_changes": _f(add - ded)}


def list_pay_apps(session: Session, company_id: int, job_id: int) -> list[dict]:
    get_job(session, company_id, job_id)
    apps = session.scalars(select(m.AiaPayApp).where(m.AiaPayApp.company_id == company_id, m.AiaPayApp.job_id == job_id)
                           .order_by(m.AiaPayApp.application_number))
    return [serialize(session, a, detail=False) for a in apps]


def _clean_line(data: dict, partial: bool = False) -> dict:
    out = {}
    for k in LINE_FIELDS:
        if k not in data:
            continue
        v = data[k]
        if k == "csi_division":
            if v in (None, ""):
                continue
            try:
                out[k] = normalize_csi_code(str(v))
            except ValueError as exc:
                raise ValidationError(f"csi_division: {exc}") from exc
        elif k == "description":
            out[k] = str(v or "").strip()[:300]
        elif k == "retainage_pct":
            out[k] = None if v in (None, "") else _num(v, k, 0, 100)
        elif k == "sort_order":
            out[k] = int(v or 0)
        elif k == "work_this_period":
            out[k] = float(_m(_num(v or 0, k)))                     # negative allowed (credit / correction)
        else:
            out[k] = float(_m(_num(v or 0, k, 0)))
    if "this_period_pct" in data and data["this_period_pct"] not in (None, "") and "work_this_period" not in data:
        out["_this_period_pct"] = _num(data["this_period_pct"], "this_period_pct", -100, 100)
    if not partial and not out.get("description"):
        out["description"] = ALL_CSI_TITLES.get(out.get("csi_division", "01"), "Work")
    return out


def _apply_header(session: Session, a: m.AiaPayApp, data: dict) -> dict:
    changed = {}
    for k in HEADER_FIELDS:
        if k not in data:
            continue
        v = data[k]
        if k == "period_to":
            if v in (None, ""):
                continue
            v = _parse_date(v, k, True)
        elif k == "contract_date":
            v = _parse_date(v, k)
        elif k == "status":
            if v not in m.AIA_STATUSES:
                raise ValidationError(f"status must be one of: {', '.join(m.AIA_STATUSES)}")
        elif k in ("owner_name", "architect_name"):
            v = (str(v).strip()[:200] or None) if v is not None else None
        elif k == "notes":
            v = (str(v)[:4000] or None) if v is not None else None
        elif k in ("retainage_work_pct", "retainage_stored_pct"):
            v = _num(v if v is not None else 0, k, 0, 100)
        elif k == "less_previous_certificates":
            v = None if v in (None, "") else float(_m(_num(v, k, 0)))
        else:                                                         # contract sums (COs may be negative)
            v = float(_m(_num(v or 0, k, None if k == "net_change_orders" else 0)))
        if getattr(a, k) != v:
            changed[k] = v
            setattr(a, k, v)
    return changed


def _seed_from_budget(session: Session, company_id: int, job: m.Job, contract_total: Decimal) -> list[dict]:
    """G703 SOV from the job's CSI budgets (revised: base + approved CO lines + manual budget entries), scaled so the SOV
    equals the contract sum to date; taxable commercial work gets a separate Mississippi contractor's tax line."""
    from . import accounting as acct
    cs = contract_summary(session, job)
    tax = _m(cs["revised_ms_tax"]) if cs.get("revised_ms_tax_applies") else ZERO
    pre_tax = max(contract_total - tax, ZERO)
    led = acct.job_ledger(session, company_id, job.id)
    divs = [(d["csi_code"], d["csi_title"] or ALL_CSI_TITLES.get(d["csi_code"], ""), _d(d["revised_budget"]))
            for d in led["divisions"] if _d(d["revised_budget"]) > 0]
    total_budget = sum((b for _, _, b in divs), ZERO)
    lines: list[dict] = []
    if total_budget > 0 and pre_tax > 0:
        run = ZERO
        for i, (code, title, b) in enumerate(divs):
            sv = pre_tax - run if i == len(divs) - 1 else money(pre_tax * b / total_budget)
            run += sv
            lines.append({"csi_division": code, "description": title, "scheduled_value": float(sv)})
    elif total_budget > 0:
        lines = [{"csi_division": c, "description": t, "scheduled_value": float(_m(b))} for c, t, b in divs]
    elif pre_tax > 0:
        lines = [{"csi_division": "01", "description": "General construction (contract sum)", "scheduled_value": float(pre_tax)}]
    if tax > 0:
        lines.append({"csi_division": "01", "description": "Mississippi contractor's tax (3.5% gross; x 1.0362694 on pre-tax)",
                      "scheduled_value": float(tax)})
    return lines


def create_pay_app(session: Session, company_id: int, job_id: int, data: dict, actor: str = "Office",
                   channel: str = "api") -> m.AiaPayApp:
    job = get_job(session, company_id, job_id)
    prev = session.scalar(select(m.AiaPayApp).where(m.AiaPayApp.job_id == job.id)
                          .order_by(m.AiaPayApp.application_number.desc()).limit(1))
    nxt = (prev.application_number if prev else 0) + 1
    cs = contract_summary(session, job)
    a = m.AiaPayApp(company_id=company_id, job_id=job.id, application_number=nxt, status="draft",
                    period_to=date.today().isoformat(), created_by=(actor or "")[:120])
    if prev is not None:                                     # carry the header forward
        for k in ("owner_name", "architect_name", "contract_date", "original_contract_sum", "retainage_work_pct",
                  "retainage_stored_pct"):
            setattr(a, k, getattr(prev, k))
        a.net_change_orders = float(cs["approved_co_total"])
    else:
        a.owner_name = job.client_name or None
        a.original_contract_sum = float(cs["original_total"])
        a.net_change_orders = float(cs["approved_co_total"])
        a.retainage_work_pct = 10.0
        a.retainage_stored_pct = 10.0
    hdr = {k: v for k, v in data.items() if k in HEADER_FIELDS and v is not None}
    hdr.pop("status", None) if hdr.get("status") is None else None
    _apply_header(session, a, hdr)
    session.add(a)
    session.flush()
    lines_in = data.get("lines") or []
    seeded = "manual"
    if lines_in:
        rows = [_clean_line(x) for x in lines_in]
    elif prev is not None and data.get("seed_from_budget", True):
        rows = []
        for pl in _lines(session, prev.id):                       # SOV is fixed across applications; D = prior G
            lm = line_math(pl, prev)
            rows.append({"csi_division": pl.csi_division, "description": pl.description,
                         "scheduled_value": lm["scheduled_value"], "work_previous": lm["total_completed_stored"],
                         "retainage_pct": pl.retainage_pct})
        seeded = "carried_forward"
    elif data.get("seed_from_budget"):
        rows = _seed_from_budget(session, company_id, job, _m(a.original_contract_sum) + _m(a.net_change_orders))
        seeded = "budget"
    else:
        rows = []
    if prev is not None and lines_in:                             # manual lines still carry D from the prior app
        prior = {(pl.csi_division, pl.description.lower()): line_math(pl, prev)["total_completed_stored"] for pl in _lines(session, prev.id)}
        for r in rows:
            if "work_previous" not in r:
                r["work_previous"] = prior.get((r.get("csi_division", "01"), r.get("description", "").lower()), 0.0)
    for i, r in enumerate(rows):
        pctp = r.pop("_this_period_pct", None)
        ln = m.AiaPayAppLine(pay_app_id=a.id, sort_order=r.pop("sort_order", (i + 1) * 10), **{
            "csi_division": "01", "work_previous": 0.0, "work_this_period": 0.0, "materials_stored": 0.0, **r})
        if pctp is not None:
            ln.work_this_period = float(money(_d(ln.scheduled_value) * _d(pctp) / 100))
        session.add(ln)
    session.flush()
    audit(session, company_id, "aia_pay_app.create", "aia_pay_app", a.id, actor, channel,
          {"job_id": job.id, "application_number": nxt, "lines": len(rows), "seeded": seeded})
    a._seeded = seeded  # type: ignore[attr-defined]
    return a


def update_pay_app(session: Session, company_id: int, pay_app_id: int, data: dict, actor: str = "Office",
                   channel: str = "api") -> m.AiaPayApp:
    a = get_pay_app(session, company_id, pay_app_id)
    old_status = a.status
    changed = _apply_header(session, a, {k: v for k, v in data.items() if k in HEADER_FIELDS})
    if data.get("lines") is not None:
        existing = {ln.id: ln for ln in _lines(session, a.id)}
        keep = set()
        for i, x in enumerate(data["lines"]):
            lid = x.get("id")
            if lid is not None and int(lid) not in existing:
                raise ValidationError(f"line {lid} is not on this pay application")
            if lid is not None and x.get("delete"):
                continue
            c = _clean_line(x, partial=lid is not None)
            pctp = c.pop("_this_period_pct", None)
            if lid is not None:
                ln = existing[int(lid)]
                for k, v in c.items():
                    setattr(ln, k, v)
            else:
                ln = m.AiaPayAppLine(pay_app_id=a.id, sort_order=c.pop("sort_order", (len(existing) + i + 1) * 10),
                                     **{"csi_division": "01", "work_previous": 0.0, "work_this_period": 0.0,
                                        "materials_stored": 0.0, **c})
                session.add(ln)
                session.flush()
            if pctp is not None:
                ln.work_this_period = float(money(_d(ln.scheduled_value) * _d(pctp) / 100))
            keep.add(ln.id)
        if data.get("replace_lines"):
            for lid, ln in existing.items():
                if lid not in keep:
                    session.delete(ln)
        else:
            for x in data["lines"]:
                if x.get("id") is not None and x.get("delete"):
                    session.delete(existing[int(x["id"])])
        changed["lines"] = len(data["lines"])
    session.flush()
    audit(session, company_id, "aia_pay_app.update", "aia_pay_app", a.id, actor, channel,
          {**changed, "status_from": old_status})
    return a


def delete_pay_app(session: Session, company_id: int, pay_app_id: int, actor: str = "Office", channel: str = "api") -> dict:
    a = get_pay_app(session, company_id, pay_app_id)
    later = session.scalar(select(func.count()).select_from(m.AiaPayApp).where(
        m.AiaPayApp.job_id == a.job_id, m.AiaPayApp.application_number > a.application_number))
    if later:
        raise ConflictError("Only the latest pay application on a job can be deleted (later applications carry its totals forward)")
    if a.status == "paid":
        raise ConflictError("A paid pay application can't be deleted")
    for ln in _lines(session, a.id):
        session.delete(ln)
    session.flush()
    audit(session, company_id, "aia_pay_app.delete", "aia_pay_app", a.id, actor, channel,
          {"job_id": a.job_id, "application_number": a.application_number})
    session.delete(a)
    session.flush()
    return {"deleted": True, "id": pay_app_id}


# ============================================================================= G702 / G703 PDF
def pay_app_pdf(session: Session, company_id: int, pay_app_id: int) -> tuple[bytes, str]:
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_CENTER, TA_RIGHT
    from reportlab.lib.pagesizes import landscape, letter
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import inch
    from reportlab.platypus import (NextPageTemplate, PageBreak, PageTemplate, Paragraph, Frame, BaseDocTemplate,
                                    Spacer, Table, TableStyle)

    from .estimating import IVORY, LETTERHEAD_CONTACT, NAVY, TAUPE, _fmt_date, _usd, _xml

    a = get_pay_app(session, company_id, pay_app_id)
    data = serialize(session, a)
    g, L, co = data["g702"], data["lines"], data["change_orders"]
    job = a.job
    navy, ivory, taupe = colors.HexColor(NAVY), colors.HexColor(IVORY), colors.HexColor(TAUPE)
    ink = colors.HexColor("#1F2430")
    ss = getSampleStyleSheet()
    base = ParagraphStyle("b", parent=ss["Normal"], fontName="Helvetica", fontSize=8.6, leading=11, textColor=ink)
    bold = ParagraphStyle("bb", parent=base, fontName="Helvetica-Bold")
    small = ParagraphStyle("s", parent=base, fontSize=7, leading=9, textColor=colors.HexColor("#555B66"))
    right = ParagraphStyle("r", parent=base, alignment=TA_RIGHT)
    rbold = ParagraphStyle("rb", parent=bold, alignment=TA_RIGHT)
    h2 = ParagraphStyle("h2", parent=base, fontName="Times-Bold", fontSize=11.5, leading=14, textColor=navy, spaceBefore=6, spaceAfter=3)
    title = ParagraphStyle("t", parent=base, fontName="Times-Bold", fontSize=14, leading=18, textColor=navy, alignment=TA_CENTER)

    def P(t, st=base):
        return Paragraph(_xml(str(t if t is not None else "")).replace("\n", "<br/>"), st)

    def plaque(width, subtitle):
        t = Table([[Paragraph(f"<font name='Times-Bold' size='20' color='{IVORY}'>CALHOUN &amp; CO</font>",
                              ParagraphStyle("p1", alignment=TA_CENTER, leading=24))],
                   [Paragraph(f"<font name='Helvetica' size='8.5' color='{IVORY}'>{_xml(subtitle)} &nbsp;&#183;&nbsp; "
                              f"MISSISSIPPI GULF COAST</font>", ParagraphStyle("p2", alignment=TA_CENTER, leading=11))],
                   [Paragraph(f"<font name='Helvetica' size='8' color='{IVORY}'>{_xml(LETTERHEAD_CONTACT)}</font>",
                              ParagraphStyle("p3", alignment=TA_CENTER, leading=10))]], colWidths=[width])
        t.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), navy), ("TOPPADDING", (0, 0), (-1, 0), 10),
                               ("BOTTOMPADDING", (0, -1), (-1, -1), 8), ("LINEBELOW", (0, -1), (-1, -1), 3, taupe)]))
        return t

    # ---------------- page 1: G702-style
    W = 7.5 * inch
    story: list = [plaque(W, "APPLICATION AND CERTIFICATE FOR PAYMENT"), Spacer(1, 8),
                   P("APPLICATION AND CERTIFICATE FOR PAYMENT (G702-STYLE)", title), Spacer(1, 6)]
    meta_rows = [["To owner", a.owner_name or (job.client_name if job else "") or "-", "Application no.", str(a.application_number)],
                 ["Project", f"{job.job_number} - {job.name}" if job else "-", "Period to", _fmt_date(a.period_to)],
                 ["Project address", (job.city_state if job and job.city_state else "-"), "Contract date", _fmt_date(a.contract_date) if a.contract_date else "-"],
                 ["From contractor", "Calhoun & Co", "Architect", a.architect_name or "-"],
                 ["Status", a.status.title(), "Contract for", "General construction"]]
    lb = ParagraphStyle("lb", parent=bold, textColor=navy)
    meta = Table([[P(r[0], lb), P(r[1]), P(r[2], lb), P(r[3])] for r in meta_rows], colWidths=[W * .17, W * .38, W * .17, W * .28])
    meta.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), ivory), ("BOX", (0, 0), (-1, -1), .6, taupe),
                              ("LINEBELOW", (0, 0), (-1, -2), .3, taupe), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                              ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3)]))
    story += [meta, P("Contractor's Application for Payment", h2),
              P("Application is made for payment, as shown below, in connection with the Contract. The Continuation Sheet "
                "(G703-style Schedule of Values) is attached.", small), Spacer(1, 3)]
    rw, rs = a.retainage_work_pct, a.retainage_stored_pct
    lines9 = [("1.", "ORIGINAL CONTRACT SUM", g["original_contract_sum"], False),
              ("2.", "Net change by change orders", g["net_change_orders"], False),
              ("3.", "CONTRACT SUM TO DATE (Line 1 +/- 2)", g["contract_sum_to_date"], True),
              ("4.", "TOTAL COMPLETED & STORED TO DATE (Column G on G703)", g["total_completed_stored"], True),
              ("5.", f"RETAINAGE:  a. {rw:g}% of completed work", g["retainage_completed_work"], False),
              ("", f"b. {rs:g}% of stored material", g["retainage_stored_materials"], False),
              ("", "Total retainage (Lines 5a + 5b, or Column I on G703)", g["total_retainage"], True),
              ("6.", "TOTAL EARNED LESS RETAINAGE (Line 4 less Line 5 total)", g["total_earned_less_retainage"], True),
              ("7.", "LESS PREVIOUS CERTIFICATES FOR PAYMENT (Line 6 from prior certificate)", g["less_previous_certificates"], False),
              ("8.", "CURRENT PAYMENT DUE", g["current_payment_due"], True),
              ("9.", "BALANCE TO FINISH, INCLUDING RETAINAGE (Line 3 less Line 6)", g["balance_to_finish_including_retainage"], False)]
    t9 = Table([[P(n, bold), P(lbl, bold if b else base), P(_usd(v), rbold if b else right)] for n, lbl, v, b in lines9],
               colWidths=[W * .06, W * .66, W * .28])
    st9 = [("LINEBELOW", (0, 0), (-1, -1), .3, taupe), ("BOX", (0, 0), (-1, -1), .6, taupe),
           ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3), ("VALIGN", (0, 0), (-1, -1), "MIDDLE")]
    st9 += [("BACKGROUND", (0, 9), (-1, 9), navy), ("TEXTCOLOR", (0, 9), (-1, 9), ivory)]
    t9.setStyle(TableStyle(st9))
    t9._cellvalues[9] = [Paragraph(f"<font color='{IVORY}'><b>8.</b></font>", base),
                         Paragraph(f"<font color='{IVORY}'><b>CURRENT PAYMENT DUE</b></font>", base),
                         Paragraph(f"<font color='{IVORY}'><b>{_xml(_usd(g['current_payment_due']))}</b></font>", right)]
    story += [t9, P("Change Order Summary", h2)]
    cot = Table([[P("Change order summary", lb), P("Additions", ParagraphStyle("x", parent=lb, alignment=TA_RIGHT)),
                  P("Deductions", ParagraphStyle("y", parent=lb, alignment=TA_RIGHT))],
                 [P("Total changes approved in previous months by Owner"), P(_usd(co["previous_additions"]), right), P(_usd(co["previous_deductions"]), right)],
                 [P("Total approved this month"), P(_usd(co["this_month_additions"]), right), P(_usd(co["this_month_deductions"]), right)],
                 [P("TOTALS", bold), P(_usd(co["total_additions"]), rbold), P(_usd(co["total_deductions"]), rbold)],
                 [P("NET CHANGES by change order", bold), P(""), P(_usd(co["net_changes"]), rbold)]],
                colWidths=[W * .52, W * .24, W * .24])
    cot.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, 0), ivory), ("BOX", (0, 0), (-1, -1), .6, taupe),
                             ("LINEBELOW", (0, 0), (-1, -1), .3, taupe), ("TOPPADDING", (0, 0), (-1, -1), 2),
                             ("BOTTOMPADDING", (0, 0), (-1, -1), 2)]))
    story.append(cot)
    cert = Table([[P("CONTRACTOR'S CERTIFICATION", lb), P("ARCHITECT'S / OWNER'S CERTIFICATE FOR PAYMENT", lb)],
                  [P("The undersigned Contractor certifies that to the best of the Contractor's knowledge, information and "
                     "belief the Work covered by this Application for Payment has been completed in accordance with the "
                     "Contract Documents, that all amounts have been paid by the Contractor for Work for which previous "
                     "Certificates for Payment were issued and payments received from the Owner, and that current payment "
                     "shown herein is now due.", small),
                   P("In accordance with the Contract Documents, based on on-site observations and the data comprising "
                     "this application, the Architect / Owner certifies that the Work has progressed as indicated, the "
                     "quality of the Work is in accordance with the Contract Documents, and the Contractor is entitled to "
                     "payment of the AMOUNT CERTIFIED.", small)],
                  [P("CONTRACTOR: Calhoun & Co\n" + LETTERHEAD_CONTACT.replace("  ", " ")),
                   P(f"AMOUNT CERTIFIED: ______________________\n(Amount applied for: {_usd(g['current_payment_due'])})")],
                  [P("By: _______________________________  Date: ____________"),
                   P("Architect: _________________________  Date: ____________")],
                  [P("Hobbs Mize, Owner"), P("Owner approval: ____________________  Date: ____________")],
                  [P("State of Mississippi, County of ____________. Subscribed and sworn before me this ____ day of "
                     "__________, 20___.  Notary Public: ____________________  My commission expires: ________", small),
                   P("This certificate is not negotiable. The AMOUNT CERTIFIED is payable only to the Contractor named "
                     "herein. Issuance, payment and acceptance of payment are without prejudice to any rights of the "
                     "Owner or Contractor under this Contract.", small)]],
                 colWidths=[W * .5, W * .5])
    cert.setStyle(TableStyle([("BOX", (0, 0), (-1, -1), .6, taupe), ("INNERGRID", (0, 0), (-1, -1), .3, taupe),
                              ("BACKGROUND", (0, 0), (-1, 0), ivory), ("VALIGN", (0, 0), (-1, -1), "TOP"),
                              ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 4)]))
    story += [Spacer(1, 6), cert, Spacer(1, 3),
              P("AIA-style form prepared by Calhoun & Co for progress billing; not an official AIA Contract Document. "
                "Mississippi contractor's tax (commercial over $10,000) is carried as its own Schedule of Values line.", small)]

    # ---------------- page 2+: G703-style continuation sheet (landscape)
    LW = 10.0 * inch
    story += [NextPageTemplate("land"), PageBreak(), plaque(LW, "CONTINUATION SHEET"), Spacer(1, 6),
              P("CONTINUATION SHEET (G703-STYLE SCHEDULE OF VALUES)", title), Spacer(1, 3),
              P(f"Application No. {a.application_number}  |  Period to {_fmt_date(a.period_to)}  |  "
                f"{job.job_number + ' - ' + job.name if job else ''}  |  Retainage {rw:g}% work / {rs:g}% stored", small), Spacer(1, 4)]
    hs = ParagraphStyle("hs", parent=base, fontName="Helvetica-Bold", fontSize=7, leading=8.5, textColor=ivory, alignment=TA_CENTER)
    cs7 = ParagraphStyle("c7", parent=base, fontSize=7.4, leading=9)
    r7 = ParagraphStyle("r7", parent=cs7, alignment=TA_RIGHT)
    rb7 = ParagraphStyle("rb7", parent=r7, fontName="Helvetica-Bold")
    head = [Paragraph(x, hs) for x in ("A<br/>ITEM / CSI", "B<br/>DESCRIPTION OF WORK", "C<br/>SCHEDULED VALUE",
                                          "D<br/>FROM PREVIOUS APPLICATION", "E<br/>THIS PERIOD",
                                          "F<br/>MATERIALS PRESENTLY STORED", "G<br/>TOTAL COMPLETED &amp; STORED (D+E+F)",
                                          "% (G / C)", "H<br/>BALANCE TO FINISH (C-G)", "I<br/>RETAINAGE")]
    rows = [head]
    for i, x in enumerate(L, 1):
        rows.append([P(f"{i}  /  {x['csi_division']}", cs7), P(x["description"], cs7), P(_usd(x["scheduled_value"]), r7),
                     P(_usd(x["work_previous"]), r7), P(_usd(x["work_this_period"]), r7), P(_usd(x["materials_stored"]), r7),
                     P(_usd(x["total_completed_stored"]), r7), P(f"{x['percent_complete']:.2f}%", r7),
                     P(_usd(x["balance_to_finish"]), r7), P(_usd(x["retainage"]), r7)])
    t = g["line_totals"]
    tot_pct = (float(t["total_completed_stored"]) / float(t["scheduled_value"]) * 100) if t["scheduled_value"] else 0.0
    rows.append([P("", cs7), P("GRAND TOTAL", ParagraphStyle("gt", parent=cs7, fontName="Helvetica-Bold")),
                 P(_usd(t["scheduled_value"]), rb7), P(_usd(t["work_previous"]), rb7), P(_usd(t["work_this_period"]), rb7),
                 P(_usd(t["materials_stored"]), rb7), P(_usd(t["total_completed_stored"]), rb7), P(f"{tot_pct:.2f}%", rb7),
                 P(_usd(t["balance_to_finish"]), rb7), P(_usd(t["retainage"]), rb7)])
    if len(rows) == 2:
        rows.insert(1, [P("", cs7), P("No Schedule of Values lines yet", cs7)] + [P("", cs7)] * 8)
    fr = [.07, .23, .09, .09, .085, .085, .1, .06, .095, .095]
    gt = Table(rows, colWidths=[LW * f for f in fr], repeatRows=1)
    gst = [("BACKGROUND", (0, 0), (-1, 0), navy), ("BOX", (0, 0), (-1, -1), .6, taupe),
           ("INNERGRID", (0, 0), (-1, -1), .25, taupe), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
           ("BACKGROUND", (0, -1), (-1, -1), ivory), ("LINEABOVE", (0, -1), (-1, -1), 1.2, navy),
           ("TOPPADDING", (0, 0), (-1, -1), 2), ("BOTTOMPADDING", (0, 0), (-1, -1), 2)]
    for r_i in range(2, len(rows) - 1, 2):
        gst.append(("BACKGROUND", (0, r_i), (-1, r_i), colors.HexColor("#FBF9F4")))
    gt.setStyle(TableStyle(gst))
    story += [gt, Spacer(1, 6),
              P(f"Current payment due this application: {_usd(g['current_payment_due'])}  |  Contract sum to date: "
                f"{_usd(g['contract_sum_to_date'])}  |  {g['percent_complete']:.2f}% complete", bold),
              P("Column I retainage = (D + E) x work retainage % (or the line's own %) + F x stored-material retainage %. "
                "Prepared by Calhoun & Co; AIA-style, not an official AIA document.", small)]

    def footer(canvas, doc):
        canvas.saveState()
        canvas.setFont("Helvetica", 7)
        canvas.setFillColor(taupe)
        w, _h = canvas._pagesize
        canvas.drawRightString(w - 0.5 * inch, 0.32 * inch, f"Calhoun & Co  |  Application #{a.application_number}  |  Page {doc.page}")
        canvas.restoreState()

    buf = io.BytesIO()
    doc = BaseDocTemplate(buf, pagesize=letter, title=f"Application for Payment #{a.application_number}", author="Calhoun & Co",
                          leftMargin=0.5 * inch, rightMargin=0.5 * inch, topMargin=0.45 * inch, bottomMargin=0.5 * inch)
    pw, ph = letter
    doc.addPageTemplates([
        PageTemplate("port", frames=[Frame(0.5 * inch, 0.5 * inch, pw - inch, ph - 0.95 * inch, id="p", leftPadding=0,
                                           rightPadding=0, topPadding=0, bottomPadding=0)], onPage=footer, pagesize=letter),
        PageTemplate("land", frames=[Frame(0.5 * inch, 0.5 * inch, ph - inch, pw - 0.95 * inch, id="l", leftPadding=0,
                                           rightPadding=0, topPadding=0, bottomPadding=0)], onPage=footer,
                     pagesize=landscape(letter))])
    doc.build(story)
    jn = "".join(c if c.isalnum() else "-" for c in (job.job_number if job else "job")).strip("-")[:30] or "job"
    return buf.getvalue(), f"Calhoun-Co-AIA-Pay-App-{jn}-{a.application_number}.pdf"
