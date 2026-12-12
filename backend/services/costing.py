"""Live job costing rollup by CSI MasterFormat division.

Conventions
- actual_materials / actual_labor are split into approved and pending (submitted from the field, not
  yet reviewed). total_actual = approved + pending, so the dashboard is live the moment a crew
  member submits. approved_actual is also returned for accounting-grade numbers.
- flagged items are EXCLUDED from actuals and reported separately (flagged_amount) until resolved.
- actual_subs = subcontractor draws (gross, before retainage): approved + paid ("approved") and pending.
  total_actual = materials + labor + subs. sub_committed = subcontract values; sub_unbilled = committed not yet
  billed; projected_cost = total_actual + sub_unbilled (alert on that is 'projected_alert').
- budget includes approved change-order budget adjustments (budget_change_orders shows how much).
- alert: ok < 85 %, warning 85 % - 100 %, over_budget > 100 % of budget. Spending on a division
  with no budget is over_budget.
"""
from __future__ import annotations

from collections import defaultdict
from decimal import Decimal
from typing import Optional

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import models as m
from .csi import ALL_CSI_TITLES, CSI_TITLES
from .operations import contract_summary, get_job, num, serialize_job
from .tax import money

WARNING_PCT = Decimal("85")
ZERO = Decimal("0")


def alert_status(budget: Decimal, actual: Decimal) -> tuple[Optional[float], str]:
    if budget <= 0:
        return (None, "over_budget" if actual > 0 else "ok")
    pct = (actual / budget * 100)
    if pct > 100:
        status = "over_budget"
    elif pct >= WARNING_PCT:
        status = "warning"
    else:
        status = "ok"
    return (float(pct.quantize(Decimal("0.1"))), status)


def _d(v) -> Decimal:
    return Decimal(str(v)) if v is not None else ZERO


def job_costing(session: Session, company_id: int, job_id: int) -> dict:
    job = get_job(session, company_id, job_id)
    budget: dict[str, Decimal] = defaultdict(lambda: ZERO)
    mat: dict[tuple[str, str], Decimal] = defaultdict(lambda: ZERO)
    lab: dict[tuple[str, str], Decimal] = defaultdict(lambda: ZERO)
    hrs: dict[tuple[str, str], Decimal] = defaultdict(lambda: ZERO)
    budget_co: dict[str, Decimal] = defaultdict(lambda: ZERO)
    subs: dict[tuple[str, str], Decimal] = defaultdict(lambda: ZERO)
    committed: dict[str, Decimal] = defaultdict(lambda: ZERO)

    for code, src, amt in session.execute(
            select(m.JobBudgetLine.csi_code, m.JobBudgetLine.source, func.sum(m.JobBudgetLine.budget_amount))
            .where(m.JobBudgetLine.company_id == company_id, m.JobBudgetLine.job_id == job.id)
            .group_by(m.JobBudgetLine.csi_code, m.JobBudgetLine.source)):
        budget[code] += _d(amt)
        if src == "change_order":
            budget_co[code] += _d(amt)
    for code, amt in session.execute(
            select(m.Subcontract.csi_code, func.sum(m.Subcontract.contract_amount))
            .where(m.Subcontract.company_id == company_id, m.Subcontract.job_id == job.id)
            .group_by(m.Subcontract.csi_code)):
        committed[code] += _d(amt)
    for code, status, amt in session.execute(
            select(m.SubcontractorDraw.csi_code, m.SubcontractorDraw.status, func.sum(m.SubcontractorDraw.gross_amount))
            .where(m.SubcontractorDraw.company_id == company_id, m.SubcontractorDraw.job_id == job.id)
            .group_by(m.SubcontractorDraw.csi_code, m.SubcontractorDraw.status)):
        subs[(code, "approved" if status == "paid" else status)] += _d(amt)
    for code, status, amt in session.execute(
            select(m.Receipt.csi_code, m.Receipt.status, func.sum(m.Receipt.amount))
            .where(m.Receipt.company_id == company_id, m.Receipt.job_id == job.id)
            .group_by(m.Receipt.csi_code, m.Receipt.status)):
        mat[(code, status)] += _d(amt)
    for code, status, cost, reg, ot in session.execute(
            select(m.TimesheetEntry.csi_code, m.TimesheetEntry.status, func.sum(m.TimesheetEntry.labor_cost),
                   func.sum(m.TimesheetEntry.regular_hours), func.sum(m.TimesheetEntry.overtime_hours))
            .where(m.TimesheetEntry.company_id == company_id, m.TimesheetEntry.job_id == job.id)
            .group_by(m.TimesheetEntry.csi_code, m.TimesheetEntry.status)):
        lab[(code, status)] += _d(cost)
        hrs[(code, status)] += _d(reg) + _d(ot)

    codes = sorted(set(budget) | {c for c, _ in mat} | {c for c, _ in lab} | {c for c, _ in subs} | set(committed))
    divisions = []
    T = defaultdict(lambda: ZERO)
    for code in codes:
        b = money(budget[code])
        ma, mp, mf = money(mat[(code, "approved")]), money(mat[(code, "pending")]), money(mat[(code, "flagged")])
        la, lp, lf = money(lab[(code, "approved")]), money(lab[(code, "pending")]), money(lab[(code, "flagged")])
        sa, sp, sf = money(subs[(code, "approved")]), money(subs[(code, "pending")]), money(subs[(code, "flagged")])
        sc = money(committed[code])
        unbilled = max(sc - sa - sp, ZERO)
        total = ma + mp + la + lp + sa + sp
        projected = total + unbilled
        pct, alert = alert_status(b, total)
        ppct, palert = alert_status(b, projected)
        divisions.append({
            "csi_code": code, "csi_title": ALL_CSI_TITLES.get(code, ""), "label": f"{code} {ALL_CSI_TITLES.get(code, '')}",
            "budget": num(b), "budget_change_orders": num(money(budget_co[code])),
            "actual_materials": {"approved": num(ma), "pending": num(mp), "total": num(ma + mp)},
            "actual_labor": {"approved": num(la), "pending": num(lp), "total": num(la + lp),
                             "hours_approved": float(hrs[(code, "approved")]),
                             "hours_pending": float(hrs[(code, "pending")])},
            "actual_subs": {"approved": num(sa), "pending": num(sp), "total": num(sa + sp)},
            "sub_committed": num(sc), "sub_unbilled": num(unbilled),
            "flagged_amount": num(mf + lf + sf),
            "approved_actual": num(ma + la + sa), "total_actual": num(total), "variance": num(b - total),
            "percent_used": pct, "alert": alert,
            "projected_cost": num(projected), "projected_percent": ppct, "projected_alert": palert,
        })
        for k, v in (("budget", b), ("mat_a", ma), ("mat_p", mp), ("lab_a", la), ("lab_p", lp), ("flag", mf + lf + sf),
                     ("sub_a", sa), ("sub_p", sp), ("sub_c", sc), ("sub_u", unbilled), ("bud_co", budget_co[code]),
                     ("hrs", hrs[(code, "approved")] + hrs[(code, "pending")])):
            T[k] += v

    total_actual = T["mat_a"] + T["mat_p"] + T["lab_a"] + T["lab_p"] + T["sub_a"] + T["sub_p"]
    projected = total_actual + T["sub_u"]
    pct, alert = alert_status(T["budget"], total_actual)
    ppct, palert = alert_status(T["budget"], projected)
    pending_d = session.scalar(select(func.count(m.SubcontractorDraw.id)).where(
        m.SubcontractorDraw.company_id == company_id, m.SubcontractorDraw.job_id == job.id,
        m.SubcontractorDraw.status == "pending"))
    retainage = session.scalar(select(func.coalesce(func.sum(m.SubcontractorDraw.retainage_held), 0)).where(
        m.SubcontractorDraw.company_id == company_id, m.SubcontractorDraw.job_id == job.id,
        m.SubcontractorDraw.status.in_(("approved", "paid"))))
    contract = contract_summary(session, job)
    pending_r = session.scalar(select(func.count(m.Receipt.id)).where(
        m.Receipt.company_id == company_id, m.Receipt.job_id == job.id, m.Receipt.status == "pending"))
    pending_t = session.scalar(select(func.count(m.TimesheetEntry.id)).where(
        m.TimesheetEntry.company_id == company_id, m.TimesheetEntry.job_id == job.id,
        m.TimesheetEntry.status == "pending"))
    pre_tax = money(job.pre_tax_contract_amount or 0)
    summary = {
        "pre_tax_contract_amount": num(pre_tax), "ms_contractors_tax": num(job.ms_contractors_tax),
        "total_contract_amount": num(job.total_contract_amount),
        "contract": contract,
        "budget": num(T["budget"]), "budget_original": num(money(T["budget"] - T["bud_co"])),
        "budget_change_orders": num(money(T["bud_co"])),
        "actual_materials": {"approved": num(T["mat_a"]), "pending": num(T["mat_p"]),
                             "total": num(T["mat_a"] + T["mat_p"])},
        "actual_labor": {"approved": num(T["lab_a"]), "pending": num(T["lab_p"]), "total": num(T["lab_a"] + T["lab_p"]),
                         "hours": float(T["hrs"])},
        "actual_subs": {"approved": num(T["sub_a"]), "pending": num(T["sub_p"]), "total": num(T["sub_a"] + T["sub_p"])},
        "sub_committed": num(T["sub_c"]), "sub_unbilled": num(T["sub_u"]),
        "sub_retainage_held": num(money(_d(retainage))),
        "flagged_amount": num(T["flag"]),
        "approved_actual": num(T["mat_a"] + T["lab_a"] + T["sub_a"]), "total_actual": num(total_actual),
        "projected_cost": num(projected), "projected_percent": ppct, "projected_alert": palert,
        "variance": num(T["budget"] - total_actual), "remaining_budget": num(T["budget"] - total_actual),
        "percent_used": pct, "alert": alert,
        "projected_gross_profit_at_budget": num(Decimal(str(contract["revised_pre_tax"])) - T["budget"]),
        "projected_gross_profit_at_cost": num(Decimal(str(contract["revised_pre_tax"])) - max(projected, T["budget"])),
        "pending_approvals": {"receipts": pending_r, "timesheets": pending_t, "draws": pending_d,
                              "total": pending_r + pending_t + pending_d},
        "divisions_warning": sum(1 for d in divisions if d["alert"] == "warning"),
        "divisions_over_budget": sum(1 for d in divisions if d["alert"] == "over_budget"),
    }
    return {"job": serialize_job(job), "summary": summary, "divisions": divisions,
            "notes": "total_actual = materials + labor + subs (approved + pending); flagged items excluded until resolved. "
                     "projected_cost adds unbilled subcontract commitments. "
                     "Alerts: ok < 85%, warning 85-100%, over_budget > 100%."}


def company_overview(session: Session, company_id: int) -> dict:
    jobs = session.scalars(select(m.Job).where(m.Job.company_id == company_id).order_by(m.Job.job_number)).all()
    out = []
    for j in jobs:
        c = job_costing(session, company_id, j.id)
        out.append({"job": c["job"], "summary": c["summary"]})
    return {"jobs": out}
