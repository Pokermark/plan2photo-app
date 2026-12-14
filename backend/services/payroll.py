"""Phase 30 (v8.14.0): Sage 100 Contractor-style payroll (5-x Payroll) replacing QuickBooks payroll.

Employees' pay setup -> a payroll run per pay period (draft) built from APPROVED timesheet lines (time clock + timesheets)
and salaries -> taxes figured from the seeded / entered withholding tables (or imported from a payroll service, or
overridden per paycheck) -> Final posts one PR journal entry per paycheck and makes the paycheck / direct-deposit
advice (cash account 1002 by default). Void reverses it and frees the time. Reports are data exports for a payroll
service / tax preparer (941, 940, MS withholding, MS UI wage report, W-2 data) - nothing is e-filed.

Federal income tax: IRS Pub 15-T Worksheet 1A (percentage method, automated payroll, W-4 2020 or later).
Mississippi: annualized - (annual wages - standard deduction - 89-350 exemption) taxed per the year's brackets, / periods.
The DOR tables are wage-bracket tables, so the formula can differ from the printed table by a few cents.
Social Security 6.2% up to the year's wage base; Medicare 1.45% + 0.9% employee-only over $200,000 (YTD).
FUTA 0.6% on the first $7,000 (assumes full state credit - Mississippi is not a credit-reduction state as far as we know;
confirm each year). Mississippi SUTA: the rate MDES assigned you and the wage base you enter (default 14,000, confirm).
"""
from __future__ import annotations

import csv
import io
from collections import defaultdict
from datetime import date, datetime, timezone
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import models as m
from .operations import ConflictError, NotFoundError, ValidationError, audit
from . import payroll_tables as T

ZERO = Decimal("0.00")
FREQ = {"weekly": 52, "biweekly": 26, "semimonthly": 24, "monthly": 12}
FED_STATUS = ("single", "mfj", "hoh")
MS_STATUS = ("single", "married", "hoh")
TAX_FIELDS = ("fit", "ss_ee", "medicare_ee", "ms_wh", "other_deductions", "ss_er", "medicare_er", "futa", "suta")
DEFAULTS = {"cash_account": 1002, "frequency": "weekly", "ss_rate": 6.2, "medicare_rate": 1.45, "addl_medicare_rate": 0.9,
            "addl_medicare_threshold": 200000, "futa_rate": 0.6, "futa_wage_base": 7000, "suta_rate": None,
            "suta_wage_base": 14000, "ss_wage_base": dict(T.SS_WAGE_BASE), "employer_ein": "", "ms_withholding_id": "",
            "ms_ui_account": "", "company_legal_name": "", "company_address": "",
            "nacha": {"bank_routing": "", "immediate_origin": "", "company_id": "", "company_name": "", "bank_name": ""}}


def _d(v: Any) -> Decimal:
    if v in (None, ""):
        return ZERO
    return Decimal(str(v)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _f(v: Any) -> float:
    return float(_d(v))


def _mask(s: str, keep: int = 4) -> str:
    s = s or ""
    return ("*" * max(0, len(s) - keep) + s[-keep:]) if s else ""


def _date(v: Any, field: str) -> date:
    if isinstance(v, date):
        return v
    try:
        return date.fromisoformat(str(v))
    except (TypeError, ValueError):
        raise ValidationError(f"{field} must be a date (YYYY-MM-DD)")


# ============================================================================= settings + tax tables
def get_settings(session: Session, cid: int) -> dict:
    row = session.scalar(select(m.PayrollSettings).where(m.PayrollSettings.company_id == cid))
    if row is None:
        row = m.PayrollSettings(company_id=cid, data={})
        session.add(row)
        session.flush()
        seed_tables(session, cid)
    data = {**DEFAULTS, **(row.data or {})}
    data["ss_wage_base"] = {**T.SS_WAGE_BASE, **((row.data or {}).get("ss_wage_base") or {})}
    data["nacha"] = {**DEFAULTS["nacha"], **((row.data or {}).get("nacha") or {})}
    return data


def settings_json(session: Session, cid: int) -> dict:
    s = get_settings(session, cid)
    warn = []
    if s.get("suta_rate") in (None, ""):
        warn.append("Enter the Mississippi unemployment (SUTA) rate MDES assigned you - SUTA is $0 until you do.")
    warn.append("SUTA wage base default 14,000 and FUTA 0.6% (full state credit) - confirm each year.")
    return {**s, "warnings": warn, "tables": list_tables(session, cid)}


def update_settings(session: Session, cid: int, data: dict, actor: str, channel: str = "api") -> dict:
    get_settings(session, cid)
    row = session.scalar(select(m.PayrollSettings).where(m.PayrollSettings.company_id == cid))
    cur = dict(row.data or {})
    for k in ("cash_account", "frequency", "futa_rate", "futa_wage_base", "suta_rate", "suta_wage_base", "employer_ein",
              "ms_withholding_id", "ms_ui_account", "company_legal_name", "company_address"):
        if k in data:
            v = data[k]
            if k == "frequency" and v not in FREQ:
                raise ValidationError("frequency must be weekly, biweekly, semimonthly or monthly")
            if k == "cash_account":
                v = int(v)
                if not (1000 <= v <= 1099):
                    raise ValidationError("The payroll cash account must be 1000-1099")
            if k in ("futa_rate", "suta_rate", "futa_wage_base", "suta_wage_base") and v not in (None, ""):
                v = float(v)
                if v < 0 or (k.endswith("rate") and v > 20):
                    raise ValidationError(f"{k} looks wrong")
            cur[k] = v
    if "ss_wage_base" in data:
        cur["ss_wage_base"] = {str(y): float(v) for y, v in (data["ss_wage_base"] or {}).items()}
    if "nacha" in data:
        n = {**(cur.get("nacha") or {}), **{k: str(v or "").strip() for k, v in (data["nacha"] or {}).items() if k in DEFAULTS["nacha"]}}
        if n.get("bank_routing") and not _aba_ok(n["bank_routing"]):
            raise ValidationError("The bank routing number fails its check digit")
        cur["nacha"] = n
    row.data = cur
    session.flush()
    audit(session, cid, "payroll.settings", "payroll_settings", row.id, actor, channel, {"keys": sorted(data)})
    return settings_json(session, cid)


def seed_tables(session: Session, cid: int) -> None:
    have = {(t.jurisdiction, t.tax_year) for t in session.scalars(select(m.PayrollTaxTable).where(m.PayrollTaxTable.company_id == cid))}
    for y, data in T.FED.items():
        if ("fed", int(y)) not in have:
            session.add(m.PayrollTaxTable(company_id=cid, jurisdiction="fed", tax_year=int(y), data=data, source=T.FED_SOURCE[y],
                                          confirmed=True, entered_by="seeded"))
    for y, data in T.MS.items():
        if ("ms", int(y)) not in have:
            session.add(m.PayrollTaxTable(company_id=cid, jurisdiction="ms", tax_year=int(y), data=data, source=T.MS_SOURCE[y],
                                          confirmed=True, entered_by="seeded"))
    session.flush()


def list_tables(session: Session, cid: int) -> list[dict]:
    return [{"id": t.id, "jurisdiction": t.jurisdiction, "tax_year": t.tax_year, "source": t.source, "confirmed": t.confirmed,
             "entered_by": t.entered_by, "data": t.data}
            for t in session.scalars(select(m.PayrollTaxTable).where(m.PayrollTaxTable.company_id == cid)
                                     .order_by(m.PayrollTaxTable.jurisdiction, m.PayrollTaxTable.tax_year))]


def _validate_table(jur: str, data: dict) -> dict:
    def rows(lst, what):
        out, last = [], -1.0
        for r in lst or []:
            over, pct = float(r["over"]), float(r["pct"])
            if over <= last or not (0 <= pct <= 60):
                raise ValidationError(f"{what}: brackets must go up and percents must be 0-60")
            last = over
            out.append({"over": over, "base": float(r.get("base") or 0), "pct": pct})
        if not out or out[0]["over"] != 0:
            raise ValidationError(f"{what}: the first bracket must start at 0")
        return out
    try:
        if jur == "fed":
            g = data["step1g"]
            t = {k: {fs: rows(data["tables"][k][fs], f"{k} {fs}") for fs in FED_STATUS} for k in ("standard", "checkbox")}
            return {"step1g": {"mfj": float(g["mfj"]), "other": float(g["other"])}, "tables": t}
        sd = data["std_deduction"]
        return {"std_deduction": {k: float(sd[k]) for k in MS_STATUS}, "brackets": rows(data["brackets"], "brackets")}
    except (KeyError, TypeError, ValueError) as exc:
        raise ValidationError(f"The table is missing something: {exc}")


def put_table(session: Session, cid: int, jur: str, year: int, data: dict, actor: str, channel: str = "api") -> dict:
    if jur not in ("fed", "ms"):
        raise ValidationError("jurisdiction must be fed or ms")
    clean = _validate_table(jur, data.get("data") or {})
    t = session.scalar(select(m.PayrollTaxTable).where(m.PayrollTaxTable.company_id == cid, m.PayrollTaxTable.jurisdiction == jur,
                                                       m.PayrollTaxTable.tax_year == int(year)))
    if t is None:
        t = m.PayrollTaxTable(company_id=cid, jurisdiction=jur, tax_year=int(year))
        session.add(t)
    t.data, t.source = clean, str(data.get("source") or "")[:2000]
    t.confirmed, t.entered_by = bool(data.get("confirmed")), actor
    session.flush()
    audit(session, cid, "payroll.tax_table", "payroll_tax_table", t.id, actor, channel, {"jurisdiction": jur, "year": year,
                                                                                        "confirmed": t.confirmed})
    return next(x for x in list_tables(session, cid) if x["id"] == t.id)


def _table(session: Session, cid: int, jur: str, year: int) -> Optional[m.PayrollTaxTable]:
    return session.scalar(select(m.PayrollTaxTable).where(m.PayrollTaxTable.company_id == cid, m.PayrollTaxTable.jurisdiction == jur,
                                                          m.PayrollTaxTable.tax_year == int(year)))


# ============================================================================= withholding math
def _bracket(rows: list[dict], amount: Decimal) -> Decimal:
    row = rows[0]
    for r in rows:
        if amount >= Decimal(str(r["over"])):
            row = r
    return Decimal(str(row.get("base") or 0)) + (amount - Decimal(str(row["over"]))) * Decimal(str(row["pct"])) / 100


def federal_withholding(table: dict, ep: m.EmployeePayroll, wages: Decimal, periods: int) -> Decimal:
    """IRS Pub 15-T Worksheet 1A (automated payroll systems, Form W-4 2020 or later)."""
    if ep.fed_exempt or wages <= 0:
        return ZERO
    annual = wages * periods + _d(ep.fed_other_income)                            # 1c + 1d = 1e
    g = ZERO if ep.fed_step2 else Decimal(str(table["step1g"]["mfj" if ep.fed_filing_status == "mfj" else "other"]))
    adjusted = max(ZERO, annual - (_d(ep.fed_deductions) + g))                     # 1i
    rows = table["tables"]["checkbox" if ep.fed_step2 else "standard"][ep.fed_filing_status]
    tentative = _bracket(rows, adjusted) / periods                                 # 2h
    after_credit = max(ZERO, tentative - _d(ep.fed_dependents) / periods)          # 3c
    return _d(after_credit + _d(ep.fed_extra))                                     # 4b


def ms_withholding(table: dict, ep: m.EmployeePayroll, wages: Decimal, periods: int) -> Decimal:
    if ep.ms_exempt or wages <= 0:
        return ZERO
    sd = Decimal(str(table["std_deduction"][ep.ms_filing_status]))
    taxable = max(ZERO, wages * periods - sd - _d(ep.ms_exemption))
    return _d(_bracket(table["brackets"], taxable) / periods + _d(ep.ms_extra))


def _ytd(session: Session, cid: int, employee_id: int, year: int, exclude_id: Optional[int] = None) -> dict:
    q = (select(m.Paycheck).join(m.PayrollRun, m.PayrollRun.id == m.Paycheck.run_id)
         .where(m.Paycheck.company_id == cid, m.Paycheck.employee_id == employee_id, m.Paycheck.status == "final",
                m.PayrollRun.check_date >= date(year, 1, 1), m.PayrollRun.check_date <= date(year, 12, 31)))
    out = defaultdict(lambda: ZERO)
    for p in session.scalars(q):
        if p.id == exclude_id:
            continue
        for k in ("gross", "net", "regular_hours", "overtime_hours") + TAX_FIELDS:
            out[k] += _d(getattr(p, k))
    return out


def calculate(session: Session, cid: int, pc: m.Paycheck, run: m.PayrollRun, s: Optional[dict] = None) -> None:
    s = s or get_settings(session, cid)
    ep = _ep(session, cid, pc.employee_id)
    year, periods = run.check_date.year, FREQ[run.frequency]
    notes: list[str] = []
    times = list(session.scalars(select(m.PaycheckTime).where(m.PaycheckTime.paycheck_id == pc.id)))
    pc.time_wages = sum((_d(t.wages) for t in times), ZERO)
    pc.time_labor_cost = sum((_d(t.labor_cost) for t in times), ZERO)
    pc.gross = _d(pc.time_wages) + _d(pc.salary) + _d(pc.other_pay)
    gross = _d(pc.gross)
    ytd = _ytd(session, cid, pc.employee_id, year, pc.id)
    calc: dict[str, Decimal] = {}
    ft = _table(session, cid, "fed", year)
    if ft is None:
        calc["fit"] = None
        notes.append(f"No federal withholding table for {year} - enter it in Payroll Setup or override / import the amount")
    else:
        calc["fit"] = federal_withholding(ft.data, ep, gross, periods)
        if not ft.confirmed:
            notes.append(f"Federal {year} table is not marked confirmed")
    mt = _table(session, cid, "ms", year)
    if mt is None:
        calc["ms_wh"] = None
        notes.append(f"No Mississippi withholding table for {year} (not published yet?) - enter it or override / import")
    else:
        calc["ms_wh"] = ms_withholding(mt.data, ep, gross, periods)
        if not mt.confirmed:
            notes.append(f"Mississippi {year} table is not marked confirmed")
    base = s["ss_wage_base"].get(str(year))
    if base is None:
        calc["ss_ee"] = calc["ss_er"] = None
        notes.append(f"No Social Security wage base for {year} - enter it in Payroll Setup")
    else:
        room = max(ZERO, Decimal(str(base)) - ytd["gross"])
        ss_wages = min(gross, room)
        calc["ss_ee"] = calc["ss_er"] = _d(ss_wages * Decimal(str(s["ss_rate"])) / 100)
    med = _d(gross * Decimal(str(s["medicare_rate"])) / 100)
    thr = Decimal(str(s["addl_medicare_threshold"]))
    over = max(ZERO, ytd["gross"] + gross - max(thr, ytd["gross"]))
    calc["medicare_ee"] = _d(med + over * Decimal(str(s["addl_medicare_rate"])) / 100)
    calc["medicare_er"] = med
    futa_room = max(ZERO, Decimal(str(s["futa_wage_base"])) - ytd["gross"])
    calc["futa"] = _d(min(gross, futa_room) * Decimal(str(s["futa_rate"])) / 100)
    if s.get("suta_rate") in (None, ""):
        calc["suta"] = ZERO
        notes.append("SUTA rate not entered - SUTA is $0")
    else:
        suta_room = max(ZERO, Decimal(str(s["suta_wage_base"])) - ytd["gross"])
        calc["suta"] = _d(min(gross, suta_room) * Decimal(str(s["suta_rate"])) / 100)
    calc["other_deductions"] = _d(ep.other_deduction)
    ov = pc.overrides or {}
    for k in TAX_FIELDS:
        if k in ov and ov[k] not in (None, ""):
            setattr(pc, k, _d(ov[k]))
        else:
            setattr(pc, k, calc[k] if calc[k] is not None else ZERO)
    missing = [k for k in TAX_FIELDS if calc.get(k) is None and k not in ov]
    if missing:
        notes.append("MISSING: " + ", ".join(missing))
    if any(k in TAX_FIELDS for k in ov):
        notes.append("Overridden / imported: " + ", ".join(sorted(k for k in ov if k in TAX_FIELDS)))
    if ep.hourly_rate in (None, 0) and times:
        notes.append("No pay rate in payroll setup - paid at the job-cost rate on the timesheets")
    pc.net = gross - sum((_d(getattr(pc, k)) for k in ("fit", "ss_ee", "medicare_ee", "ms_wh", "other_deductions")), ZERO)
    pc.calc_notes = notes
    session.flush()


# ============================================================================= employees
def _ep(session: Session, cid: int, employee_id: int, create: bool = True) -> m.EmployeePayroll:
    ep = session.scalar(select(m.EmployeePayroll).where(m.EmployeePayroll.company_id == cid, m.EmployeePayroll.employee_id == employee_id))
    if ep is None and create:
        emp = session.get(m.Employee, employee_id)
        if emp is None or emp.company_id != cid:
            raise NotFoundError(f"Employee {employee_id} not found")
        ep = m.EmployeePayroll(company_id=cid, employee_id=employee_id, on_payroll=False, legal_name=emp.name)
        session.add(ep)
        session.flush()
    return ep


def _ep_json(e: m.Employee, ep: Optional[m.EmployeePayroll], reveal: bool = False) -> dict:
    base = {"employee_id": e.id, "name": e.name, "role": e.role, "active": e.active, "job_cost_rate": _f(e.burdened_hourly_rate),
            "setup": ep is not None}
    if ep is None:
        return {**base, "on_payroll": False}
    return {**base, "on_payroll": ep.on_payroll, "pay_type": ep.pay_type, "hourly_rate": _f(ep.hourly_rate) if ep.hourly_rate is not None else None,
            "salary_per_period": _f(ep.salary_per_period), "frequency": ep.frequency, "legal_name": ep.legal_name,
            "ssn": ep.ssn if reveal else _mask(ep.ssn), "ssn_on_file": bool(ep.ssn), "address1": ep.address1, "city": ep.city,
            "state": ep.state, "zip": ep.zip, "hire_date": ep.hire_date.isoformat() if ep.hire_date else None,
            "fed_filing_status": ep.fed_filing_status, "fed_step2": ep.fed_step2, "fed_dependents": _f(ep.fed_dependents),
            "fed_other_income": _f(ep.fed_other_income), "fed_deductions": _f(ep.fed_deductions), "fed_extra": _f(ep.fed_extra),
            "fed_exempt": ep.fed_exempt, "ms_filing_status": ep.ms_filing_status, "ms_exemption": _f(ep.ms_exemption),
            "ms_extra": _f(ep.ms_extra), "ms_exempt": ep.ms_exempt, "other_deduction": _f(ep.other_deduction),
            "other_deduction_label": ep.other_deduction_label, "dd_enabled": ep.dd_enabled,
            "dd_routing": ep.dd_routing if reveal else _mask(ep.dd_routing), "dd_account": ep.dd_account if reveal else _mask(ep.dd_account),
            "dd_account_type": ep.dd_account_type}


def list_employees(session: Session, cid: int) -> list[dict]:
    eps = {e.employee_id: e for e in session.scalars(select(m.EmployeePayroll).where(m.EmployeePayroll.company_id == cid))}
    return [_ep_json(e, eps.get(e.id)) for e in session.scalars(select(m.Employee).where(m.Employee.company_id == cid)
                                                                .order_by(m.Employee.active.desc(), m.Employee.name))]


def _aba_ok(r: str) -> bool:
    if len(r) != 9 or not r.isdigit():
        return False
    w = [3, 7, 1] * 3
    return sum(int(c) * k for c, k in zip(r, w)) % 10 == 0


def update_employee(session: Session, cid: int, employee_id: int, data: dict, actor: str, channel: str = "api") -> dict:
    ep = _ep(session, cid, employee_id)
    money_f = ("hourly_rate", "salary_per_period", "fed_dependents", "fed_other_income", "fed_deductions", "fed_extra",
               "ms_exemption", "ms_extra", "other_deduction")
    for k, v in data.items():
        if k in money_f:
            if k == "hourly_rate" and v in (None, ""):
                ep.hourly_rate = None
                continue
            val = _d(v)
            if val < 0:
                raise ValidationError(f"{k} can't be negative")
            setattr(ep, k, val)
        elif k in ("on_payroll", "fed_step2", "fed_exempt", "ms_exempt", "dd_enabled"):
            setattr(ep, k, bool(v))
        elif k == "pay_type":
            if v not in ("hourly", "salary"):
                raise ValidationError("pay_type must be hourly or salary")
            ep.pay_type = v
        elif k == "frequency":
            if v not in FREQ:
                raise ValidationError("frequency must be weekly, biweekly, semimonthly or monthly")
            ep.frequency = v
        elif k == "fed_filing_status":
            if v not in FED_STATUS:
                raise ValidationError("Federal filing status must be single, mfj or hoh")
            ep.fed_filing_status = v
        elif k == "ms_filing_status":
            if v not in MS_STATUS:
                raise ValidationError("Mississippi filing status must be single, married or hoh")
            ep.ms_filing_status = v
        elif k == "ssn":
            digits = "".join(ch for ch in str(v or "") if ch.isdigit())
            if digits and len(digits) != 9:
                raise ValidationError("SSN must have 9 digits")
            if digits or v == "":
                ep.ssn = digits
        elif k in ("dd_routing", "dd_account"):
            digits = "".join(ch for ch in str(v or "") if ch.isdigit())
            if not digits:
                continue
            if k == "dd_routing" and not _aba_ok(digits):
                raise ValidationError("The routing number fails its check digit")
            if k == "dd_account" and not (4 <= len(digits) <= 17):
                raise ValidationError("Bank account numbers are 4-17 digits")
            setattr(ep, k, digits)
        elif k == "dd_account_type":
            if v not in ("checking", "savings"):
                raise ValidationError("Account type must be checking or savings")
            ep.dd_account_type = v
        elif k == "hire_date":
            ep.hire_date = _date(v, "hire_date") if v else None
        elif k in ("legal_name", "address1", "city", "state", "zip", "other_deduction_label"):
            setattr(ep, k, str(v or "").strip()[:200 if k in ("legal_name", "address1") else 100])
    if ep.dd_enabled and not (ep.dd_routing and ep.dd_account):
        raise ValidationError("Direct deposit needs the routing and account numbers")
    if ep.pay_type == "salary" and ep.on_payroll and _d(ep.salary_per_period) <= 0:
        raise ValidationError("Enter the salary per pay period")
    session.flush()
    audit(session, cid, "payroll.employee", "employee", employee_id, actor, channel,
          {"fields": sorted(k for k in data if k not in ("ssn", "dd_routing", "dd_account")) +
           (["ssn"] if "ssn" in data else []) + (["bank"] if ("dd_routing" in data or "dd_account" in data) else [])})
    return _ep_json(session.get(m.Employee, employee_id), ep)


# ============================================================================= payroll runs
def _run(session: Session, cid: int, rid: int) -> m.PayrollRun:
    r = session.get(m.PayrollRun, int(rid))
    if r is None or r.company_id != cid:
        raise NotFoundError(f"Payroll {rid} not found")
    return r


def _pc(session: Session, cid: int, pid: int) -> m.Paycheck:
    p = session.get(m.Paycheck, int(pid))
    if p is None or p.company_id != cid:
        raise NotFoundError(f"Paycheck {pid} not found")
    return p


def create_run(session: Session, cid: int, data: dict, actor: str, channel: str = "api") -> dict:
    s = get_settings(session, cid)
    ps, pe = _date(data.get("period_start"), "period_start"), _date(data.get("period_end"), "period_end")
    cd = _date(data.get("check_date") or pe.isoformat(), "check_date")
    if pe < ps:
        raise ValidationError("The period end is before the start")
    freq = data.get("frequency") or s["frequency"]
    if freq not in FREQ:
        raise ValidationError("frequency must be weekly, biweekly, semimonthly or monthly")
    if session.scalar(select(m.PayrollRun.id).where(m.PayrollRun.company_id == cid, m.PayrollRun.status == "draft",
                                                    m.PayrollRun.frequency == freq).limit(1)):
        raise ConflictError("Finish or delete the open draft payroll first")
    run = m.PayrollRun(company_id=cid, period_start=ps, period_end=pe, check_date=cd, frequency=freq,
                       cash_account=int(data.get("cash_account") or s["cash_account"]), status="draft", created_by=actor,
                       notes=str(data.get("notes") or "")[:2000])
    session.add(run)
    session.flush()
    from .payables import get_setup
    get_setup(session, cid, run.cash_account)
    only = {int(x) for x in (data.get("employee_ids") or [])}
    paid = set(session.scalars(select(m.PaycheckTime.timesheet_entry_id).where(m.PaycheckTime.company_id == cid)))
    eps = {e.employee_id: e for e in session.scalars(select(m.EmployeePayroll).where(m.EmployeePayroll.company_id == cid,
                                                                                    m.EmployeePayroll.on_payroll.is_(True)))}
    times = defaultdict(list)
    skipped = defaultdict(lambda: ZERO)
    for t in session.scalars(select(m.TimesheetEntry).where(m.TimesheetEntry.company_id == cid, m.TimesheetEntry.status == "approved",
                                                            m.TimesheetEntry.work_date >= ps, m.TimesheetEntry.work_date <= pe)
                             .order_by(m.TimesheetEntry.work_date, m.TimesheetEntry.id)):
        if t.id in paid or (only and t.employee_id not in only):
            continue
        ep = eps.get(t.employee_id)
        if ep is None or ep.frequency != freq:
            skipped[t.employee_id] += _d(t.regular_hours) + _d(t.overtime_hours)
            continue
        times[t.employee_id].append(t)
    made = 0
    for eid, ep in eps.items():
        if (only and eid not in only) or ep.frequency != freq:
            continue
        emp = session.get(m.Employee, eid)
        if emp is None or not emp.active:
            continue
        ts = times.get(eid, [])
        salary = _d(ep.salary_per_period) if ep.pay_type == "salary" else ZERO
        if not ts and salary <= 0:
            continue
        pc = m.Paycheck(company_id=cid, run_id=run.id, employee_id=eid, salary=salary, overrides={}, calc_notes=[],
                        method="dd" if ep.dd_enabled else "check", status="draft")
        session.add(pc)
        session.flush()
        reg = ot = ZERO
        for t in ts:
            rate = _d(ep.hourly_rate) if ep.hourly_rate not in (None, 0) else _d(t.hourly_rate_snapshot)
            mult = Decimal(str(t.overtime_multiplier_snapshot or 1.5))
            wages = _d(_d(t.regular_hours) * rate + _d(t.overtime_hours) * rate * mult) if ep.pay_type == "hourly" else ZERO
            session.add(m.PaycheckTime(company_id=cid, paycheck_id=pc.id, timesheet_entry_id=t.id, wages=wages, labor_cost=_d(t.labor_cost)))
            reg += _d(t.regular_hours)
            ot += _d(t.overtime_hours)
        pc.regular_hours, pc.overtime_hours = reg, ot
        session.flush()
        calculate(session, cid, pc, run, s)
        made += 1
    audit(session, cid, "payroll.create", "payroll_run", run.id, actor, channel,
          {"period": f"{ps}..{pe}", "check_date": cd.isoformat(), "paychecks": made})
    out = serialize_run(session, cid, run)
    names = {e.id: e.name for e in session.scalars(select(m.Employee).where(m.Employee.company_id == cid))}
    out["skipped"] = [{"employee_id": k, "name": names.get(k, ""), "hours": _f(v),
                       "reason": "Not set up for payroll" if k not in eps else "Different pay frequency"} for k, v in skipped.items()]
    return out


def _pc_json(session: Session, cid: int, p: m.Paycheck, names: dict, disb: Optional[m.Disbursement]) -> dict:
    return {"id": p.id, "employee_id": p.employee_id, "employee": names.get(p.employee_id, ""), "regular_hours": _f(p.regular_hours),
            "overtime_hours": _f(p.overtime_hours), "time_wages": _f(p.time_wages), "salary": _f(p.salary), "other_pay": _f(p.other_pay),
            "other_pay_memo": p.other_pay_memo, "gross": _f(p.gross), **{k: _f(getattr(p, k)) for k in TAX_FIELDS},
            "net": _f(p.net), "employer_taxes": _f(_d(p.ss_er) + _d(p.medicare_er) + _d(p.futa) + _d(p.suta)),
            "overrides": p.overrides or {}, "notes": p.calc_notes or [], "method": p.method, "status": p.status,
            "check_number": disb.check_number if disb else None, "disbursement_id": disb.id if disb else None,
            "printed": bool(disb and disb.status in ("printed", "issued")), "void_date": p.void_date.isoformat() if p.void_date else None}


def serialize_run(session: Session, cid: int, run: m.PayrollRun) -> dict:
    names = {e.id: e.name for e in session.scalars(select(m.Employee).where(m.Employee.company_id == cid))}
    disb = {d.paycheck_id: d for d in session.scalars(select(m.Disbursement).where(m.Disbursement.company_id == cid,
                                                                                  m.Disbursement.kind == "payroll"))}
    pcs = list(session.scalars(select(m.Paycheck).where(m.Paycheck.run_id == run.id).order_by(m.Paycheck.id)))
    rows = [_pc_json(session, cid, p, names, disb.get(p.id)) for p in pcs]
    live = [r for r in rows if r["status"] != "void"]
    tot = {k: _f(sum((_d(r[k]) for r in live), ZERO)) for k in ("gross", "net", "employer_taxes") + TAX_FIELDS}
    missing = any(any(n.startswith("MISSING") for n in r["notes"]) for r in live)
    return {"id": run.id, "period_start": run.period_start.isoformat(), "period_end": run.period_end.isoformat(),
            "check_date": run.check_date.isoformat(), "frequency": run.frequency, "cash_account": run.cash_account,
            "status": run.status, "notes": run.notes, "paychecks": rows, "totals": tot, "count": len(live), "has_missing": missing,
            "finalized_by": run.finalized_by}


def list_runs(session: Session, cid: int) -> list[dict]:
    out = []
    for r in session.scalars(select(m.PayrollRun).where(m.PayrollRun.company_id == cid).order_by(m.PayrollRun.check_date.desc(), m.PayrollRun.id.desc()).limit(200)):
        pcs = list(session.scalars(select(m.Paycheck).where(m.Paycheck.run_id == r.id, m.Paycheck.status != "void")))
        out.append({"id": r.id, "period_start": r.period_start.isoformat(), "period_end": r.period_end.isoformat(),
                    "check_date": r.check_date.isoformat(), "frequency": r.frequency, "status": r.status, "count": len(pcs),
                    "gross": _f(sum((_d(p.gross) for p in pcs), ZERO)), "net": _f(sum((_d(p.net) for p in pcs), ZERO))})
    return out


def update_paycheck(session: Session, cid: int, pid: int, data: dict, actor: str, channel: str = "api") -> dict:
    p = _pc(session, cid, pid)
    run = _run(session, cid, p.run_id)
    if p.status != "draft":
        raise ValidationError("Only paychecks in a draft payroll can be changed - void a final paycheck instead")
    if "other_pay" in data:
        p.other_pay = _d(data["other_pay"])
    if "other_pay_memo" in data:
        p.other_pay_memo = str(data["other_pay_memo"] or "")[:120]
    if "method" in data:
        if data["method"] not in ("check", "dd"):
            raise ValidationError("method must be check or dd")
        if data["method"] == "dd" and not _ep(session, cid, p.employee_id).dd_enabled:
            raise ValidationError("Set up direct deposit for this employee first")
        p.method = data["method"]
    if "overrides" in data:
        ov = {}
        for k, v in (data["overrides"] or {}).items():
            if k not in TAX_FIELDS:
                raise ValidationError(f"Unknown tax field {k}")
            if v not in (None, ""):
                if _d(v) < 0:
                    raise ValidationError(f"{k} can't be negative")
                ov[k] = str(_d(v))
        p.overrides = ov
    calculate(session, cid, p, run)
    audit(session, cid, "payroll.paycheck_edit", "paycheck", p.id, actor, channel, {"fields": sorted(data)})
    return serialize_run(session, cid, run)


def recalc_run(session: Session, cid: int, rid: int) -> dict:
    run = _run(session, cid, rid)
    if run.status != "draft":
        raise ValidationError("This payroll is final")
    s = get_settings(session, cid)
    for p in session.scalars(select(m.Paycheck).where(m.Paycheck.run_id == run.id)):
        calculate(session, cid, p, run, s)
    return serialize_run(session, cid, run)


def import_amounts(session: Session, cid: int, rid: int, text: str, actor: str, channel: str = "api") -> dict:
    """CSV from a payroll service: employee (name or id) + any of fit, ss_ee, medicare_ee, ms_wh, other_deductions, ss_er,
    medicare_er, futa, suta. The amounts replace the figured ones for those paychecks (shown as imported)."""
    run = _run(session, cid, rid)
    if run.status != "draft":
        raise ValidationError("This payroll is final")
    rows = list(csv.DictReader(io.StringIO(text or "")))
    if not rows:
        raise ValidationError("The file has no rows (first row = column names)")
    names = {e.name.strip().lower(): e.id for e in session.scalars(select(m.Employee).where(m.Employee.company_id == cid))}
    pcs = {p.employee_id: p for p in session.scalars(select(m.Paycheck).where(m.Paycheck.run_id == run.id))}
    done, problems = 0, []
    for i, r in enumerate(rows, start=2):
        key = (r.get("employee") or r.get("employee_id") or r.get("name") or "").strip()
        eid = int(key) if key.isdigit() else names.get(key.lower())
        p = pcs.get(eid)
        if p is None:
            problems.append(f"Row {i}: no paycheck for '{key}' in this payroll")
            continue
        ov = dict(p.overrides or {})
        for k in TAX_FIELDS:
            v = (r.get(k) or "").strip().replace("$", "").replace(",", "")
            if v:
                try:
                    ov[k] = str(_d(v))
                except Exception:                           # noqa: BLE001 - report bad cells, keep going
                    problems.append(f"Row {i}: {k} '{v}' is not a number")
        p.overrides = ov
        calculate(session, cid, p, run)
        done += 1
    audit(session, cid, "payroll.import", "payroll_run", run.id, actor, channel, {"rows": len(rows), "applied": done})
    return {**serialize_run(session, cid, run), "imported": done, "problems": problems}


def delete_run(session: Session, cid: int, rid: int, actor: str, channel: str = "api") -> dict:
    run = _run(session, cid, rid)
    if run.status != "draft":
        raise ValidationError("Only a draft payroll can be deleted - void the paychecks of a final payroll")
    for p in session.scalars(select(m.Paycheck).where(m.Paycheck.run_id == run.id)):
        session.delete(p)
    session.flush()
    session.delete(run)
    session.flush()
    audit(session, cid, "payroll.delete", "payroll_run", rid, actor, channel, {})
    return {"deleted": rid}


def finalize_run(session: Session, cid: int, rid: int, actor: str, channel: str = "api") -> dict:
    run = _run(session, cid, rid)
    if run.status != "draft":
        raise ValidationError("This payroll is already final")
    s = get_settings(session, cid)
    pcs = list(session.scalars(select(m.Paycheck).where(m.Paycheck.run_id == run.id)))
    if not pcs:
        raise ValidationError("This payroll has no paychecks")
    names = {e.id: e.name for e in session.scalars(select(m.Employee).where(m.Employee.company_id == cid))}
    for p in pcs:
        calculate(session, cid, p, run, s)
        if any(n.startswith("MISSING") for n in (p.calc_notes or [])):
            raise ValidationError(f"{names.get(p.employee_id)}: {p.calc_notes[-1] if p.calc_notes else 'taxes missing'} - enter the "
                                  "table or override / import the amounts")
        if _d(p.net) < 0:
            raise ValidationError(f"{names.get(p.employee_id)}: net pay is negative")
    for p in pcs:
        ep = _ep(session, cid, p.employee_id)
        p.status = "final"
        agg = defaultdict(lambda: ZERO)
        for t in time_lines(session, cid, p.id):
            agg[(t["job_id"], t["csi_code"])] += _d(t["wages"]) - _d(t["labor_cost"])
        p.overrides = {**(p.overrides or {}), "_gl_diffs": [{"job_id": j, "csi_code": c, "amount": str(v)} for (j, c), v in agg.items() if v]}
        if _d(p.net) > 0:
            dd = p.method == "dd"
            session.add(m.Disbursement(company_id=cid, kind="payroll", cash_account=run.cash_account, method="eft" if dd else "check",
                                       payee=(ep.legal_name or names.get(p.employee_id, ""))[:200],
                                       payee_address="\n".join(x for x in [ep.address1, " ".join(x for x in [ep.city, ep.state, ep.zip] if x)] if x),
                                       employee_id=p.employee_id, paycheck_id=p.id, check_date=run.check_date, amount=_d(p.net),
                                       memo=f"Payroll {run.period_start:%m/%d}-{run.period_end:%m/%d/%Y}" + (" direct deposit" if dd else ""),
                                       status="issued" if dd else "open", gl_lines=[], print_count=0, spoiled_numbers=[], created_by=actor))
    run.status, run.finalized_by, run.finalized_at = "final", actor, datetime.now(timezone.utc)
    session.flush()
    audit(session, cid, "payroll.finalize", "payroll_run", run.id, actor, channel,
          {"paychecks": len(pcs), "gross": str(sum((_d(p.gross) for p in pcs), ZERO))})
    return serialize_run(session, cid, run)


def void_paycheck(session: Session, cid: int, pid: int, data: dict, actor: str, channel: str = "api") -> dict:
    from .payables import cleared_line_for
    p = _pc(session, cid, pid)
    run = _run(session, cid, p.run_id)
    if p.status != "final":
        raise ValidationError("Only a final paycheck can be voided")
    d = session.scalar(select(m.Disbursement).where(m.Disbursement.company_id == cid, m.Disbursement.paycheck_id == p.id))
    if d is not None and cleared_line_for(session, cid, d):
        raise ValidationError("This paycheck cleared the bank on a finished reconciliation - it can't be voided")
    vd = _date(data.get("void_date") or date.today().isoformat(), "void_date")
    if vd < run.check_date:
        raise ValidationError("The void date can't be before the check date")
    p.status, p.void_date, p.void_reason = "void", vd, str(data.get("reason") or "")[:300]
    if d is not None:
        d.status, d.void_date, d.void_reason = "void", vd, p.void_reason
    for t in session.scalars(select(m.PaycheckTime).where(m.PaycheckTime.paycheck_id == p.id)):
        session.delete(t)                                   # the time can be paid again
    session.flush()
    audit(session, cid, "payroll.void", "paycheck", p.id, actor, channel, {"void_date": vd.isoformat(), "reason": p.void_reason})
    return serialize_run(session, cid, run)


def time_lines(session: Session, cid: int, pid: int) -> list[dict]:
    out = []
    for pt, t in session.execute(select(m.PaycheckTime, m.TimesheetEntry).join(m.TimesheetEntry, m.TimesheetEntry.id == m.PaycheckTime.timesheet_entry_id)
                                 .where(m.PaycheckTime.paycheck_id == int(pid), m.PaycheckTime.company_id == cid)):
        out.append({"timesheet_id": t.id, "work_date": t.work_date.isoformat(), "job_id": t.job_id, "csi_code": t.csi_code,
                    "regular_hours": _f(t.regular_hours), "overtime_hours": _f(t.overtime_hours), "wages": _f(pt.wages),
                    "labor_cost": _f(pt.labor_cost)})
    return out


# ============================================================================= GL (called from gl._desired)
def gl_entries(session: Session, cid: int, add, A, jn) -> None:
    names = {e.id: e.name for e in session.scalars(select(m.Employee).where(m.Employee.company_id == cid))}
    runs = {r.id: r for r in session.scalars(select(m.PayrollRun).where(m.PayrollRun.company_id == cid))}
    from . import gl
    accts = gl._accounts(session, cid)
    for p in session.scalars(select(m.Paycheck).where(m.Paycheck.company_id == cid, m.Paycheck.status.in_(("final", "void")))):
        run = runs[p.run_id]
        who = names.get(p.employee_id, "")
        lines = []
        labor_cost = _d(p.time_labor_cost)
        diffs = (p.overrides or {}).get("_gl_diffs") or []      # frozen at Final (the time links go away on void)
        lines.append({"account_id": A("accrued_payroll"), "debit": labor_cost, "subaccount": who, "memo": "Timesheet wages accrued"})
        for x in diffs:
            amt = _d(x["amount"])
            lines.append({"account_id": A("direct_labor"), ("debit" if amt > 0 else "credit"): abs(amt), "job_id": x["job_id"],
                          "csi_code": x["csi_code"], "cost_type": 2, "subaccount": jn(x["job_id"]),
                          "memo": f"{who}: actual pay vs. job-cost rate"})
        office = _d(p.salary) + _d(p.other_pay)
        lines.append({"account_id": A("payroll_salaries"), "debit": office, "subaccount": who, "memo": p.other_pay_memo or "Salary / other pay"})
        lines += [{"account_id": A("payroll_fit"), "credit": _d(p.fit), "subaccount": who, "memo": "Federal income tax withheld"},
                  {"account_id": A("payroll_fica"), "credit": _d(p.ss_ee) + _d(p.medicare_ee), "subaccount": who, "memo": "Employee SS / Medicare"},
                  {"account_id": A("payroll_ms"), "credit": _d(p.ms_wh), "subaccount": who, "memo": "MS income tax withheld"},
                  {"account_id": A("payroll_other_ded"), "credit": _d(p.other_deductions), "subaccount": who, "memo": "Other deductions"}]
        cash = accts.get(int(run.cash_account))
        if cash is None:
            raise ValidationError(f"Payroll cash account {run.cash_account} is missing from the chart of accounts")
        lines.append({"account_id": cash.id, "credit": _d(p.net), "subaccount": who, "memo": f"Net pay {who}"})
        er = _d(p.ss_er) + _d(p.medicare_er) + _d(p.futa) + _d(p.suta)
        lines += [{"account_id": A("accrued_burden"), "debit": er, "subaccount": who, "memo": "Employer payroll taxes"},
                  {"account_id": A("payroll_fica"), "credit": _d(p.ss_er) + _d(p.medicare_er), "subaccount": who, "memo": "Employer SS / Medicare"},
                  {"account_id": A("payroll_futa"), "credit": _d(p.futa), "subaccount": who, "memo": "FUTA"},
                  {"account_id": A("payroll_suta"), "credit": _d(p.suta), "subaccount": who, "memo": "MS SUTA"}]
        d = session.scalar(select(m.Disbursement).where(m.Disbursement.company_id == cid, m.Disbursement.paycheck_id == p.id))
        ref = (f"Paycheck {d.check_number}" if d is not None and d.check_number else ("Direct deposit" if p.method == "dd" else "Paycheck")) + f" - {who}"
        desc = f"Payroll {run.period_start:%m/%d}-{run.period_end:%m/%d/%Y} - {who}"
        add("paycheck", p.id, run.check_date, "PR", ref, desc, None, lines)
        if p.status == "void" and p.void_date:
            rev = [{**ln, "debit": _d(ln.get("credit") or 0), "credit": _d(ln.get("debit") or 0)} for ln in lines]
            add("paycheck_void", p.id, p.void_date, "PR", ref + " VOID", "VOID " + desc, None, rev)


# ============================================================================= paycheck / advice PDF
def paycheck_pdf(session: Session, cid: int, rid: int, start: Optional[int], actor: str, channel: str = "api") -> bytes:
    from . import payables as pay
    run = _run(session, cid, rid)
    if run.status != "final":
        raise ValidationError("Finish the payroll before printing paychecks")
    ds = list(session.scalars(select(m.Disbursement).join(m.Paycheck, m.Paycheck.id == m.Disbursement.paycheck_id)
                              .where(m.Disbursement.company_id == cid, m.Paycheck.run_id == run.id, m.Disbursement.status != "void")
                              .order_by(m.Disbursement.id)))
    if not ds:
        raise ValidationError("Nothing to print")
    to_print = [d.id for d in ds if d.method == "check" and d.status == "open"]
    if to_print:
        pay.assign_numbers(session, cid, to_print, start, actor, channel)
    return pay.check_pdf(session, cid, ds, stub_rows=lambda d: _stub(session, cid, d))


def _stub(session: Session, cid: int, d: m.Disbursement) -> dict:
    p = session.get(m.Paycheck, d.paycheck_id)
    run = session.get(m.PayrollRun, p.run_id)
    ytd = _ytd(session, cid, p.employee_id, run.check_date.year)
    rows = [["Regular hours", f"{_f(p.regular_hours):,.2f}", "", f"{_f(ytd['regular_hours']):,.2f}"],
            ["Overtime hours", f"{_f(p.overtime_hours):,.2f}", "", f"{_f(ytd['overtime_hours']):,.2f}"],
            ["Gross pay", "", f"{_f(p.gross):,.2f}", f"{_f(ytd['gross']):,.2f}"],
            ["Federal income tax", "", f"{_f(p.fit):,.2f}", f"{_f(ytd['fit']):,.2f}"],
            ["Social Security", "", f"{_f(p.ss_ee):,.2f}", f"{_f(ytd['ss_ee']):,.2f}"],
            ["Medicare", "", f"{_f(p.medicare_ee):,.2f}", f"{_f(ytd['medicare_ee']):,.2f}"],
            ["Mississippi income tax", "", f"{_f(p.ms_wh):,.2f}", f"{_f(ytd['ms_wh']):,.2f}"]]
    if _d(p.other_deductions):
        rows.append([_ep(session, cid, p.employee_id).other_deduction_label or "Other deduction", "", f"{_f(p.other_deductions):,.2f}",
                     f"{_f(ytd['other_deductions']):,.2f}"])
    if _d(p.other_pay):
        rows.insert(2, [p.other_pay_memo or "Other pay", "", f"{_f(p.other_pay):,.2f}", ""])
    rows.append([f"Period {run.period_start:%m/%d/%Y} - {run.period_end:%m/%d/%Y}", "", "", ""])
    return {"head": ["Earnings / deductions", "Hours", "This check", "Year to date"], "rows": rows, "xs": [0.5, 4.2, 5.6, 7.0],
            "right": {1, 2, 3}, "wide": 0, "total": f"{_f(p.net):,.2f}", "total_label": "Net pay"}


# ============================================================================= exports (for a payroll service / tax preparer)
def _paychecks(session: Session, cid: int, start: date, end: date) -> list[tuple[m.Paycheck, m.PayrollRun]]:
    return list(session.execute(select(m.Paycheck, m.PayrollRun).join(m.PayrollRun, m.PayrollRun.id == m.Paycheck.run_id)
                                .where(m.Paycheck.company_id == cid, m.Paycheck.status == "final", m.PayrollRun.check_date >= start,
                                       m.PayrollRun.check_date <= end).order_by(m.PayrollRun.check_date, m.Paycheck.id)))


def _quarter(year: int, q: Optional[int]) -> tuple[date, date]:
    if not q:
        return date(year, 1, 1), date(year, 12, 31)
    if q not in (1, 2, 3, 4):
        raise ValidationError("quarter must be 1-4")
    sm = 3 * (q - 1) + 1
    end = date(year, sm + 3, 1) if q < 4 else date(year + 1, 1, 1)
    return date(year, sm, 1), date.fromordinal(end.toordinal() - 1)


def register_report(session: Session, cid: int, start: date, end: date) -> dict:
    names = {e.id: e.name for e in session.scalars(select(m.Employee).where(m.Employee.company_id == cid))}
    disb = {d.paycheck_id: d for d in session.scalars(select(m.Disbursement).where(m.Disbursement.company_id == cid, m.Disbursement.kind == "payroll"))}
    rows = []
    for p, r in _paychecks(session, cid, start, end):
        d = disb.get(p.id)
        rows.append({"check_date": r.check_date.isoformat(), "employee": names.get(p.employee_id, ""), "check_number": d.check_number if d else None,
                     "method": p.method, "regular_hours": _f(p.regular_hours), "overtime_hours": _f(p.overtime_hours), "gross": _f(p.gross),
                     **{k: _f(getattr(p, k)) for k in TAX_FIELDS}, "net": _f(p.net)})
    keys = ("regular_hours", "overtime_hours", "gross", "net") + TAX_FIELDS
    return {"start": start.isoformat(), "end": end.isoformat(), "rows": rows, "totals": {k: round(sum(x[k] for x in rows), 2) for k in keys}}


def report_941(session: Session, cid: int, year: int, quarter: int) -> dict:
    s = get_settings(session, cid)
    start, end = _quarter(year, quarter)
    emps, wages, fit, ssw, medw, addl = set(), ZERO, ZERO, ZERO, ZERO, ZERO
    month = defaultdict(lambda: ZERO)
    base = Decimal(str(s["ss_wage_base"].get(str(year)) or 0))
    for p, r in _paychecks(session, cid, start, end):
        emps.add(p.employee_id)
        prior = sum((_d(x.gross) for x, rr in _paychecks(session, cid, date(year, 1, 1), r.check_date)
                     if x.employee_id == p.employee_id and (rr.check_date < r.check_date or x.id < p.id)), ZERO)
        g = _d(p.gross)
        wages += g
        fit += _d(p.fit)
        ssw += max(ZERO, min(g, base - prior)) if base else ZERO
        medw += g
        addl += max(ZERO, prior + g - max(Decimal("200000"), prior))
        month[r.check_date.month] += _d(p.fit) + _d(p.ss_ee) + _d(p.ss_er) + _d(p.medicare_ee) + _d(p.medicare_er)
    ss_tax, med_tax, addl_tax = _d(ssw * Decimal("0.124")), _d(medw * Decimal("0.029")), _d(addl * Decimal("0.009"))
    total = fit + ss_tax + med_tax + addl_tax
    months = [start.month, start.month + 1, start.month + 2]
    return {"form": "941 worksheet (not a filed return)", "year": year, "quarter": quarter, "employees_paid": len(emps),
            "line2_wages": _f(wages), "line3_fit": _f(fit), "line5a_ss_wages": _f(ssw), "line5a_ss_tax": _f(ss_tax),
            "line5c_medicare_wages": _f(medw), "line5c_medicare_tax": _f(med_tax), "line5d_addl_medicare_wages": _f(addl),
            "line5d_addl_medicare_tax": _f(addl_tax), "line6_total_taxes_before_adjustments": _f(total),
            "monthly_liability": {str(mo): _f(month.get(mo, ZERO)) for mo in months},
            "note": "Line 7 (fractions of cents) and deposits are for the payroll service. Figures come from final paychecks."}


def report_940(session: Session, cid: int, year: int) -> dict:
    s = get_settings(session, cid)
    tot, taxable, q = ZERO, ZERO, defaultdict(lambda: ZERO)
    base = Decimal(str(s["futa_wage_base"]))
    by_emp = defaultdict(lambda: ZERO)
    for p, r in _paychecks(session, cid, date(year, 1, 1), date(year, 12, 31)):
        g = _d(p.gross)
        tot += g
        t = max(ZERO, min(g, base - by_emp[p.employee_id]))
        by_emp[p.employee_id] += g
        taxable += t
        q[(r.check_date.month - 1) // 3 + 1] += _d(p.futa)
    return {"form": "940 summary (not a filed return)", "year": year, "line3_total_payments": _f(tot),
            "line6_over_7000": _f(tot - taxable), "line7_futa_taxable_wages": _f(taxable),
            "line8_futa_tax": _f(taxable * Decimal(str(s["futa_rate"])) / 100), "quarterly_liability": {str(k): _f(q.get(k, ZERO)) for k in (1, 2, 3, 4)}}


def report_ms_withholding(session: Session, cid: int, year: int, quarter: Optional[int]) -> dict:
    start, end = _quarter(year, quarter)
    month = defaultdict(lambda: [ZERO, ZERO])
    for p, r in _paychecks(session, cid, start, end):
        month[r.check_date.month][0] += _d(p.gross)
        month[r.check_date.month][1] += _d(p.ms_wh)
    rows = [{"month": mo, "ms_wages": _f(v[0]), "ms_withheld": _f(v[1])} for mo, v in sorted(month.items())]
    return {"form": "Mississippi withholding summary (89-105 data, not a filed return)", "year": year, "quarter": quarter,
            "rows": rows, "total_wages": round(sum(x["ms_wages"] for x in rows), 2), "total_withheld": round(sum(x["ms_withheld"] for x in rows), 2)}


def _w2_rows(session: Session, cid: int, year: int, reveal: bool) -> list[dict]:
    s = get_settings(session, cid)
    base = Decimal(str(s["ss_wage_base"].get(str(year)) or 0))
    agg = defaultdict(lambda: defaultdict(lambda: ZERO))
    for p, r in _paychecks(session, cid, date(year, 1, 1), date(year, 12, 31)):
        a = agg[p.employee_id]
        for k in ("gross", "fit", "ss_ee", "medicare_ee", "ms_wh"):
            a[k] += _d(getattr(p, k))
    names = {e.id: e.name for e in session.scalars(select(m.Employee).where(m.Employee.company_id == cid))}
    rows = []
    for eid, a in agg.items():
        ep = _ep(session, cid, eid, create=False)
        ss_w = min(a["gross"], base) if base else a["gross"]
        rows.append({"employee_id": eid, "name": (ep.legal_name if ep and ep.legal_name else names.get(eid, "")),
                     "ssn": (ep.ssn if reveal else _mask(ep.ssn)) if ep else "", "address": (ep.address1 if ep else ""),
                     "city": ep.city if ep else "", "state": ep.state if ep else "", "zip": ep.zip if ep else "",
                     "box1_wages": _f(a["gross"]), "box2_fit": _f(a["fit"]), "box3_ss_wages": _f(ss_w), "box4_ss_tax": _f(a["ss_ee"]),
                     "box5_medicare_wages": _f(a["gross"]), "box6_medicare_tax": _f(a["medicare_ee"]), "box15_state": "MS",
                     "box15_state_id": s.get("ms_withholding_id") or "", "box16_state_wages": _f(a["gross"]), "box17_state_tax": _f(a["ms_wh"])})
    return sorted(rows, key=lambda x: x["name"].lower())


def report_w2(session: Session, cid: int, year: int) -> dict:
    return {"form": "W-2 data (not filed - give to your payroll service)", "year": year, "rows": _w2_rows(session, cid, year, False),
            "note": "No pre-tax deductions are tracked, so boxes 1, 3 and 5 are gross pay (SS wages capped at the wage base)."}


def report_ms_ui(session: Session, cid: int, year: int, quarter: int, reveal: bool = False) -> dict:
    s = get_settings(session, cid)
    start, end = _quarter(year, quarter)
    base = Decimal(str(s["suta_wage_base"]))
    agg = defaultdict(lambda: [ZERO, ZERO, ZERO])
    for p, r in _paychecks(session, cid, start, end):
        prior = sum((_d(x.gross) for x, rr in _paychecks(session, cid, date(year, 1, 1), r.check_date)
                     if x.employee_id == p.employee_id and (rr.check_date < r.check_date or x.id < p.id)), ZERO)
        g = _d(p.gross)
        agg[p.employee_id][0] += g
        agg[p.employee_id][1] += max(ZERO, min(g, base - prior))
        agg[p.employee_id][2] += _d(p.suta)
    names = {e.id: e.name for e in session.scalars(select(m.Employee).where(m.Employee.company_id == cid))}
    rows = []
    for eid, (g, t, su) in agg.items():
        ep = _ep(session, cid, eid, create=False)
        rows.append({"employee": (ep.legal_name if ep and ep.legal_name else names.get(eid, "")), "ssn": (ep.ssn if reveal else _mask(ep.ssn)) if ep else "",
                     "gross_wages": _f(g), "taxable_wages": _f(t), "suta": _f(su)})
    return {"form": "Mississippi UI quarterly wage report data (MDES, not filed)", "year": year, "quarter": quarter,
            "ui_account": s.get("ms_ui_account") or "", "rows": rows, "total_gross": round(sum(x["gross_wages"] for x in rows), 2),
            "total_taxable": round(sum(x["taxable_wages"] for x in rows), 2), "total_suta": round(sum(x["suta"] for x in rows), 2)}


def to_csv(rows: list[dict]) -> str:
    out = io.StringIO()
    if rows:
        w = csv.DictWriter(out, fieldnames=list(rows[0].keys()))
        w.writeheader()
        for r in rows:
            w.writerow(r)
    return out.getvalue()


def summary_csv(d: dict) -> str:
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(["field", "value"])
    for k, v in d.items():
        if isinstance(v, dict):
            for kk, vv in v.items():
                w.writerow([f"{k}.{kk}", vv])
        elif not isinstance(v, list):
            w.writerow([k, v])
    return out.getvalue()


# ============================================================================= direct deposit (CSV + NACHA PPD)
def _dd_items(session: Session, cid: int, rid: int) -> tuple[m.PayrollRun, list[dict]]:
    run = _run(session, cid, rid)
    if run.status != "final":
        raise ValidationError("Finish the payroll first")
    names = {e.id: e.name for e in session.scalars(select(m.Employee).where(m.Employee.company_id == cid))}
    items = []
    for p in session.scalars(select(m.Paycheck).where(m.Paycheck.run_id == run.id, m.Paycheck.status == "final", m.Paycheck.method == "dd")):
        ep = _ep(session, cid, p.employee_id)
        if _d(p.net) <= 0:
            continue
        items.append({"employee_id": p.employee_id, "name": ep.legal_name or names.get(p.employee_id, ""), "routing": ep.dd_routing,
                      "account": ep.dd_account, "type": ep.dd_account_type, "amount": _d(p.net)})
    if not items:
        raise ValidationError("No direct-deposit paychecks in this payroll")
    return run, items


def dd_csv(session: Session, cid: int, rid: int) -> str:
    run, items = _dd_items(session, cid, rid)
    return to_csv([{"effective_date": run.check_date.isoformat(), "employee": i["name"], "routing": i["routing"], "account": i["account"],
                    "account_type": i["type"], "amount": f"{i['amount']:.2f}"} for i in items])


def dd_nacha(session: Session, cid: int, rid: int) -> str:
    """NACHA PPD credit file (94-character records, blocked to 10). Test / prenote it with your bank before live use."""
    run, items = _dd_items(session, cid, rid)
    n = get_settings(session, cid)["nacha"]
    need = [k for k in ("bank_routing", "immediate_origin", "company_id", "company_name") if not n.get(k)]
    if need:
        raise ValidationError("Payroll Setup > Direct deposit file needs: " + ", ".join(need))
    now = datetime.now()
    up = lambda s, w: str(s or "").upper()[:w].ljust(w)          # noqa: E731
    num = lambda v, w: str(v).rjust(w, "0")[-w:]                  # noqa: E731
    odfi = n["bank_routing"][:8]
    recs = ["1" + "01" + " " + n["bank_routing"] + up(n["immediate_origin"], 10).replace(" ", " ") + now.strftime("%y%m%d%H%M") + "A094101"
            + up(n.get("bank_name"), 23) + up(n["company_name"], 23) + up("", 8)]
    recs.append("5" + "220" + up(n["company_name"], 16) + up("", 20) + up(n["company_id"], 10) + "PPD" + up("PAYROLL", 10)
                + up(run.check_date.strftime("%b %d"), 6) + run.check_date.strftime("%y%m%d") + "   " + "1" + odfi + num(1, 7))
    hash_, total = 0, 0
    for k, i in enumerate(items, start=1):
        code = "22" if i["type"] == "checking" else "32"
        cents = int((i["amount"] * 100).to_integral_value())
        hash_ += int(i["routing"][:8])
        total += cents
        recs.append("6" + code + i["routing"][:8] + i["routing"][8] + up(i["account"], 17) + num(cents, 10) + up(str(i["employee_id"]), 15)
                    + up(i["name"], 22) + "  " + "0" + odfi + num(k, 7))
    recs.append("8" + "220" + num(len(items), 6) + num(hash_, 10) + num(0, 12) + num(total, 12) + up(n["company_id"], 10) + up("", 19)
                + up("", 6) + odfi + num(1, 7))
    lines_so_far = len(recs) + 1
    blocks = -(-lines_so_far // 10)
    recs.append("9" + num(1, 6) + num(blocks, 6) + num(len(items), 8) + num(hash_, 10) + num(0, 12) + num(total, 12) + up("", 39))
    while len(recs) % 10:
        recs.append("9" * 94)
    for r in recs:
        if len(r) != 94:
            raise ValidationError(f"NACHA record length {len(r)} (internal error)")
    return "\n".join(recs) + "\n"
