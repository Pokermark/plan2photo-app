"""Phase 32 (v8.16.0): Sage 100 Contractor-style reports, built on the GL, vendor, AP / AR and payroll data the app
already keeps. Every report returns one table document (columns + rows + notes) that the Reports tab draws, prints and
exports to PDF / CSV, so all reports look and export the same way.

Report numbers (1.1, 3.2, 4.3 ...) are THIS APP'S menu labels, grouped the way Sage 100 Contractor groups its numbered
menus (1 General Ledger, 2 Receivables, 3 Payables, 4 Job Cost, 5 Payroll). They are labels only - they have not been
checked against Sage's own report numbers.

Mississippi contractor's tax: commercial contracts over $10,000 only - pre-tax total x 1.0362694 (shown on the job cost
and WIP reports through services/tax.py). Revenue, margin, earned revenue and over / under billing are pre-tax."""
from __future__ import annotations

import csv
import io
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Optional

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import models as m
from . import gl as gl_svc
from .gl import COST_TYPE_NAMES, COST_TYPE_NO, CREDIT_TYPES, SOURCE_NAMES, TEMP_TYPES, TYPE_LABELS
from .operations import NotFoundError, ValidationError

ZERO = Decimal("0")
HUNDRED = Decimal("100")
NUMBER_NOTE = ("Report numbers (1.1, 3.2, 4.3 ...) are this app's labels, grouped like Sage 100 Contractor's numbered menus. "
               "They are labels only - not checked against Sage's own report numbers.")
PRINT_DENIED = "Your security group doesn't have the Print right for reports (Setup > Security Groups)."

GROUPS = (("1", "General Ledger"), ("2", "Accounts Receivable"), ("3", "Accounts Payable"), ("4", "Job Cost"),
          ("5", "Payroll"))
# key, label number, group, title, permissions needed (all of them), description, filters
CATALOG: tuple[tuple[str, str, str, str, tuple[str, ...], str, tuple[str, ...]], ...] = (
    ("trial-balance", "1.1", "1", "Trial Balance", ("reports.financial",),
     "Every account's debit / credit balance as of a date (same figures as Accounting > Trial Balance).", ("as_of", "include_zero")),
    ("balance-sheet", "1.2", "1", "Balance Sheet", ("reports.financial",),
     "Assets, liabilities and equity as of a date, next to a comparative date.", ("as_of", "compare_as_of")),
    ("income-statement", "1.3", "1", "Income Statement", ("reports.financial",),
     "Period and year-to-date income and expense, with prior-year or prior-period comparatives.", ("start", "end", "compare")),
    ("gl-detail", "1.4", "1", "General Ledger Detail", ("reports.financial",),
     "The journal lines behind a balance: filter by account, job, CSI division, cost type and source.",
     ("start", "end", "account", "job_id", "csi_code", "cost_type", "source")),
    ("ar-aging", "2.1", "2", "AR Aging", ("reports.vendor",),
     "Open receivables by job, aged current / 1-30 / 31-60 / 61-90 / 90+, with retainage receivable.", ("as_of",)),
    ("ap-aging", "3.1", "3", "AP Aging", ("reports.vendor",),
     "Open payables by vendor, aged current / 1-30 / 31-60 / 61-90 / 90+, with retainage payable.", ("as_of",)),
    ("vendor-payments", "3.2", "3", "Vendor Payment History", ("reports.vendor",),
     "Checks and EFTs paid to vendors, by vendor, for a date range.", ("start", "end", "vendor", "include_void")),
    ("1099-summary", "3.3", "3", "1099 Summary", ("reports.vendor",),
     "Payments per vendor for a tax year, the 1099 threshold and missing-information warnings.", ("year",)),
    ("job-cost-summary", "4.1", "4", "Job Cost Summary by Job", ("reports.jobcost",),
     "Budget vs actual vs committed for every job, variance, % of budget used and % complete.", ("start", "end", "status")),
    ("job-cost-division", "4.2", "4", "Job Cost by CSI Division & Cost Type", ("reports.jobcost",),
     "One job's budget, committed and actual cost by CSI division, split by cost type.", ("job_id", "start", "end")),
    ("wip-schedule", "4.3", "4", "WIP Schedule (Over / Under Billing)", ("reports.jobcost", "costing.full"),
     "Work in progress: contract, estimated cost, % complete, earned revenue, billed and over / under billing.", ("as_of", "status")),
    ("budget-alerts", "4.4", "4", "Budget Alerts (90% / 100% incl. committed)", ("reports.jobcost",),
     "Cost codes at 90% or more of the revised budget, counting actual cost plus open commitments (POs, subcontracts).", ("status",)),
    ("payroll-register", "5.1", "5", "Payroll Register", ("payroll.view",),
     "Finished paychecks for a date range: hours, gross, withholding, employer taxes and net.", ("start", "end")),
)
# Links to existing screens (no report of their own): label number, group, title, permissions (any), accounting sub-tab
LINKS = (("1.5", "1", "GL Account Inquiry (Accounting tab)", ("gl.view",), "gl-inq"),
         ("1.6", "1", "Journal (Accounting tab)", ("gl.view",), "gl-je"),
         ("3.4", "3", "Check Register (Accounting tab)", ("checks.view",), "cash-reg"),
         ("5.2", "5", "Payroll tax reports: 941, 940, MS withholding, MS UI, W-2 (Payroll screen)", ("payroll.view",), "payroll"))
CAT = {c[0]: c for c in CATALOG}
FULL_BOOKS = ("trial-balance", "balance-sheet", "income-statement")


# ----------------------------------------------------------------------------- helpers
def _d(v: Any) -> Decimal:
    return v if isinstance(v, Decimal) else Decimal(str(v or 0))


def _f(v: Any) -> float:
    return float(_d(v).quantize(Decimal("0.01")))


def _pct(part: Decimal, whole: Decimal) -> Optional[float]:
    if whole is None or _d(whole) == 0:
        return None
    return float((_d(part) / _d(whole) * HUNDRED).quantize(Decimal("0.1")))


def _date(v: Any, field: str) -> Optional[date]:
    if v in (None, ""):
        return None
    if isinstance(v, date):
        return v
    try:
        return date.fromisoformat(str(v)[:10])
    except ValueError:
        raise ValidationError(f"{field} must be a date (YYYY-MM-DD)")


def _int(v: Any, field: str) -> Optional[int]:
    if v in (None, ""):
        return None
    try:
        return int(v)
    except (TypeError, ValueError):
        raise ValidationError(f"{field} must be a number")


def _bool(v: Any) -> bool:
    return str(v).strip().lower() in ("1", "true", "yes", "on")


def _minus_year(d: date) -> date:
    try:
        return d.replace(year=d.year - 1)
    except ValueError:                                   # Feb 29 -> Feb 28
        return d.replace(year=d.year - 1, day=28)


def _col(key: str, label: str, kind: str = "text") -> dict:
    return {"key": key, "label": label, "kind": kind}


def _row(t: str, cells: dict, drill: Optional[dict] = None, cdrill: Optional[dict] = None, label: Optional[str] = None) -> dict:
    r = {"t": t, "c": cells}
    if drill:
        r["drill"] = drill
    if cdrill:
        r["cdrill"] = cdrill
    if label is not None:
        r["label"] = label
    return r


def _gl_drill(**kw) -> dict:
    params = {k: (v.isoformat() if isinstance(v, date) else v) for k, v in kw.items() if v not in (None, "")}
    return {"kind": "report", "key": "gl-detail", "params": params}


def _doc(key: str, subtitle: str, columns: list, rows: list, params: dict, summary: Optional[list] = None,
         notes: Optional[list] = None, options: Optional[dict] = None) -> dict:
    k, num, grp, title, _perms, desc, filters = CAT[key]
    return {"key": key, "number": num, "group": grp, "group_title": dict(GROUPS)[grp], "title": title, "description": desc,
            "subtitle": subtitle, "filters": list(filters), "params": params, "columns": columns, "rows": rows,
            "summary": summary or [], "notes": [*(notes or []), NUMBER_NOTE], "options": options or {}}


def _company(session: Session, cid: int) -> str:
    c = session.get(m.Company, cid)
    return c.name if c else ""


def _st(session: Session, cid: int):
    return gl_svc.ensure_gl(session, cid)


def _fy_start(st, d: date) -> date:
    fy, _ = gl_svc.period_of(d, st.fiscal_year_end_month)
    return gl_svc.fiscal_year_start(fy, st.fiscal_year_end_month)


def _accts(session: Session, cid: int) -> list:
    return sorted(gl_svc._accounts(session, cid).values(), key=lambda a: a.number)


def _jobs(session: Session, cid: int) -> dict[int, m.Job]:
    return {j.id: j for j in session.scalars(select(m.Job).where(m.Job.company_id == cid).order_by(m.Job.job_number))}


def _job_options(session: Session, cid: int) -> list[dict]:
    return [{"id": j.id, "label": f"{j.job_number} {j.name}".strip(), "status": j.status} for j in _jobs(session, cid).values()]


# ----------------------------------------------------------------------------- menu + security
def allowed(p, key: str) -> bool:
    if key == "gl-detail":
        return p.can("reports.financial", "reports.jobcost")
    return all(p.can(x) for x in CAT[key][4])


def check(p, key: str) -> None:
    if key not in CAT:
        raise NotFoundError(f"Report {key} not found")
    if not allowed(p, key):
        raise PermissionError("Your security group doesn't have access to this report window (Setup > Security Groups).")
    if key in FULL_BOOKS and p.gl_sources is not None:
        raise PermissionError("Your security group can only see some GL transaction sources, so full financial statements "
                              "are not available to you.")


def menu(p) -> dict:
    groups = []
    for g, title in GROUPS:
        items = [{"key": k, "number": num, "title": t, "description": desc, "filters": list(fl), "kind": "report"}
                 for k, num, grp, t, _perms, desc, fl in CATALOG if grp == g and allowed(p, k)
                 and (k != "gl-detail" or p.can("reports.financial"))]
        items += [{"key": "link:" + sub, "number": num, "title": t, "kind": "link", "tab": "accounting", "sub": sub}
                  for num, grp, t, perms, sub in LINKS if grp == g and p.can(*perms)]
        items.sort(key=lambda x: [int(n) for n in x["number"].split(".")])
        if items:
            groups.append({"number": g, "title": title, "items": items})
    return {"groups": groups, "can_print": p.can("reports.print"), "number_note": NUMBER_NOTE,
            "print_note": "Print, PDF and CSV need the Print right (Setup > Security Groups)."}


# ----------------------------------------------------------------------------- 1.1 trial balance
def trial_balance(session: Session, cid: int, p, q: dict) -> dict:
    st = _st(session, cid)
    as_of = _date(q.get("as_of"), "as_of") or date.today()
    tb = gl_svc.trial_balance(session, cid, as_of, _bool(q.get("include_zero")))
    fys = _fy_start(st, as_of)
    cols = [_col("number", "Account"), _col("name", "Name"), _col("debit", "Debit", "money"), _col("credit", "Credit", "money")]
    rows, typ = [], None
    for r in tb["rows"]:
        if r["account_type"] != typ:
            typ = r["account_type"]
            rows.append(_row("group", {}, label=r["type_label"]))
        rows.append(_row("row", {"number": r["number"], "name": r["name"] + (f" ({r['note']})" if r.get("note") else ""),
                                 "debit": r["debit"] or None, "credit": r["credit"] or None},
                         drill=_gl_drill(account=r["number"], start=fys, end=as_of)))
    rows.append(_row("grand", {"number": "", "name": "Totals", "debit": tb["total_debit"], "credit": tb["total_credit"]}))
    summ = [{"label": "Status", "value": "In balance" if tb["in_balance"] else "Out of balance", "kind": "text"},
            {"label": "Fiscal year / period", "value": f"{tb['fiscal_year']} / {tb['period']}", "kind": "text"}]
    return _doc("trial-balance", f"As of {as_of.isoformat()}", cols, rows, {"as_of": as_of.isoformat(),
                "include_zero": _bool(q.get("include_zero"))}, summ,
                ["Income and expense accounts show this fiscal year only; earlier years' net income is in Retained Earnings."])


# ----------------------------------------------------------------------------- 1.2 balance sheet
ASSET_TYPES = ("cash", "current_asset", "wip_asset", "fixed_asset", "accum_depreciation", "other_asset")
LIAB_TYPES = ("current_liability", "long_term_liability")


def _bs(session: Session, cid: int, st, as_of: date) -> tuple[dict, Decimal]:
    """Natural-sign balance per account number as of a date, plus current fiscal-year net income (credit-positive)."""
    fys = _fy_start(st, as_of)
    accts = _accts(session, cid)
    allb = gl_svc._balances(session, cid, None, as_of)
    prior = gl_svc._balances(session, cid, None, fys - timedelta(days=1))
    prior_pl = sum((prior.get(a.id, ZERO) for a in accts if a.account_type in TEMP_TYPES), ZERO)      # debit-positive
    ytd_pl = sum((allb.get(a.id, ZERO) - prior.get(a.id, ZERO) for a in accts if a.account_type in TEMP_TYPES), ZERO)
    re_num = (st.posting_accounts or {}).get("retained_earnings", 3900)
    out = {}
    for a in accts:
        if a.account_type in TEMP_TYPES:
            continue
        bal = allb.get(a.id, ZERO)
        if a.number == re_num:
            bal += prior_pl
        out[a.number] = bal if a.account_type in ASSET_TYPES else -bal
    return out, -ytd_pl


def balance_sheet(session: Session, cid: int, p, q: dict) -> dict:
    st = _st(session, cid)
    as_of = _date(q.get("as_of"), "as_of") or date.today()
    fys = _fy_start(st, as_of)
    cmp_raw = q.get("compare_as_of")
    cmp = None if str(cmp_raw or "").lower() == "none" else (_date(cmp_raw, "compare_as_of") or (fys - timedelta(days=1)))
    cur, ni = _bs(session, cid, st, as_of)
    prv, ni_p = _bs(session, cid, st, cmp) if cmp else ({}, ZERO)
    accts = {a.number: a for a in _accts(session, cid)}
    cols = [_col("number", "Account"), _col("name", "Name"), _col("amount", as_of.isoformat(), "money")]
    if cmp:
        cols += [_col("compare", cmp.isoformat(), "money"), _col("change", "Change", "money")]

    def line(cells, a, b, t="row", drill=None, label=None):
        c = {**cells, "amount": _f(a)}
        if cmp:
            c.update({"compare": _f(b), "change": _f(a - b)})
        return _row(t, c, drill=drill, label=label)

    rows = []
    T = {}

    def section(title, types):
        rows.append(_row("group", {}, label=title))
        st_a = st_b = ZERO
        for typ in types:
            nums = [n for n, a in accts.items() if a.account_type == typ and (cur.get(n) or prv.get(n))]
            if not nums:
                continue
            rows.append(_row("group2", {}, label=TYPE_LABELS.get(typ, typ)))
            ta = tb = ZERO
            for n in sorted(nums):
                a, b = cur.get(n, ZERO), prv.get(n, ZERO)
                ta, tb = ta + a, tb + b
                rows.append(line({"number": n, "name": accts[n].short_name}, a, b,
                                 drill=_gl_drill(account=n, start=_fy_start(st, as_of), end=as_of)))
            rows.append(line({"number": "", "name": "Total " + TYPE_LABELS.get(typ, typ)}, ta, tb, "sub"))
            st_a, st_b = st_a + ta, st_b + tb
        return st_a, st_b

    ta, tb = section("Assets", ASSET_TYPES)
    rows.append(line({"number": "", "name": "Total Assets"}, ta, tb, "total"))
    la, lb = section("Liabilities", LIAB_TYPES)
    rows.append(line({"number": "", "name": "Total Liabilities"}, la, lb, "total"))
    ea, eb = section("Equity", ("equity",))
    rows.append(line({"number": "", "name": "Current year net income (loss)"}, ni, ni_p,
                     drill={"kind": "report", "key": "income-statement", "params": {"start": fys.isoformat(), "end": as_of.isoformat()}}))
    ea, eb = ea + ni, eb + ni_p
    rows.append(line({"number": "", "name": "Total Equity"}, ea, eb, "total"))
    rows.append(line({"number": "", "name": "Total Liabilities & Equity"}, la + ea, lb + eb, "grand"))
    ok = ta == la + ea
    summ = [{"label": "Total assets", "value": _f(ta), "kind": "money"},
            {"label": "Total liabilities", "value": _f(la), "kind": "money"},
            {"label": "Total equity", "value": _f(ea), "kind": "money"},
            {"label": "Status", "value": "In balance" if ok else "Out of balance", "kind": "text"}]
    return _doc("balance-sheet", f"As of {as_of.isoformat()}" + (f" compared with {cmp.isoformat()}" if cmp else ""), cols, rows,
                {"as_of": as_of.isoformat(), "compare_as_of": cmp.isoformat() if cmp else "none"}, summ,
                ["Comparative defaults to the last day of the prior fiscal year.",
                 "Earlier fiscal years' net income is included in Retained Earnings; this year's is shown as current year net income."])


# ----------------------------------------------------------------------------- 1.3 income statement
IS_SECTIONS = (("operating_income", "Operating Income"), ("direct_expense", "Direct Expense"),
               ("equipment_expense", "Equipment / Shop Expense"), ("overhead_expense", "Overhead Expense"),
               ("admin_expense", "Administrative Expense"), ("other_income", "Other Income"),
               ("other_expense", "Other Expense"), ("income_tax", "Income Taxes"))


def _is_amounts(session: Session, cid: int, start: date, end: date) -> dict[int, Decimal]:
    """Natural-sign income / expense per account number (income credit-positive, expense debit-positive)."""
    bal = gl_svc._balances(session, cid, start, end)
    out = {}
    for a in _accts(session, cid):
        if a.account_type in TEMP_TYPES:
            v = bal.get(a.id, ZERO)
            out[a.number] = -v if a.account_type in CREDIT_TYPES else v
    return out


def income_statement(session: Session, cid: int, p, q: dict) -> dict:
    st = _st(session, cid)
    start, end = _date(q.get("start"), "start"), _date(q.get("end"), "end")
    if not start and not end:
        fy, per = gl_svc.period_of(date.today(), st.fiscal_year_end_month)
        start, end = gl_svc.period_range(fy, per, st.fiscal_year_end_month)
    elif not start:
        fy, per = gl_svc.period_of(end, st.fiscal_year_end_month)
        start = gl_svc.period_range(fy, per, st.fiscal_year_end_month)[0]
    elif not end:
        end = date.today()
    if start > end:
        raise ValidationError("start must be on or before end")
    compare = (q.get("compare") or "prior_year").lower()
    if compare not in ("prior_year", "prior_period", "none"):
        raise ValidationError("compare must be prior_year, prior_period or none")
    fys = _fy_start(st, end)
    if compare == "prior_period":
        days = (end - start).days + 1
        cs, ce = start - timedelta(days=days), start - timedelta(days=1)
    else:
        cs, ce = _minus_year(start), _minus_year(end)
    per, ytd = _is_amounts(session, cid, start, end), _is_amounts(session, cid, fys, end)
    has_cmp = compare != "none"
    pc = _is_amounts(session, cid, cs, ce) if has_cmp else {}
    yc = _is_amounts(session, cid, _minus_year(fys), _minus_year(end)) if has_cmp else {}
    accts = {a.number: a for a in _accts(session, cid)}
    inc_p = sum((v for n, v in per.items() if accts[n].account_type == "operating_income"), ZERO)
    inc_y = sum((v for n, v in ytd.items() if accts[n].account_type == "operating_income"), ZERO)
    cols = [_col("number", "Account"), _col("name", "Name"), _col("period", "Period", "money"), _col("period_pct", "% of income", "pct")]
    if has_cmp:
        cols.append(_col("period_cmp", "Prior year period" if compare == "prior_year" else "Prior period", "money"))
    cols += [_col("ytd", "Year to date", "money"), _col("ytd_pct", "% of income", "pct")]
    if has_cmp:
        cols += [_col("ytd_cmp", "Prior year to date", "money"), _col("ytd_change", "YTD change", "money")]

    def cells(name, number, a, b, c, d):
        x = {"number": number, "name": name, "period": _f(a), "period_pct": _pct(a, inc_p), "ytd": _f(c), "ytd_pct": _pct(c, inc_y)}
        if has_cmp:
            x.update({"period_cmp": _f(b), "ytd_cmp": _f(d), "ytd_change": _f(c - d)})
        return x

    rows, tot = [], {}
    for typ, title in IS_SECTIONS:
        nums = sorted(n for n, a in accts.items() if a.account_type == typ and (per.get(n) or ytd.get(n) or pc.get(n) or yc.get(n)))
        s = [ZERO] * 4
        if nums:
            rows.append(_row("group", {}, label=title))
            for n in nums:
                v = (per.get(n, ZERO), pc.get(n, ZERO), ytd.get(n, ZERO), yc.get(n, ZERO))
                s = [s[i] + v[i] for i in range(4)]
                rows.append(_row("row", cells(accts[n].short_name, n, *v),
                                 drill=_gl_drill(account=n, start=start, end=end),
                                 cdrill={"ytd": _gl_drill(account=n, start=fys, end=end),
                                         **({"period_cmp": _gl_drill(account=n, start=cs, end=ce),
                                             "ytd_cmp": _gl_drill(account=n, start=_minus_year(fys), end=_minus_year(end))} if has_cmp else {})}))
            rows.append(_row("sub", cells("Total " + title, "", *s)))
        tot[typ] = s

    def comb(*parts):
        return [sum((sg * tot[t][i] for sg, t in parts), ZERO) for i in range(4)]
    gp = comb((1, "operating_income"), (-1, "direct_expense"))
    rows.append(_row("total", cells("Gross Profit", "", *gp)))
    noi = [gp[i] - tot["equipment_expense"][i] - tot["overhead_expense"][i] - tot["admin_expense"][i] for i in range(4)]
    rows.append(_row("total", cells("Net Operating Income", "", *noi)))
    nbt = [noi[i] + tot["other_income"][i] - tot["other_expense"][i] for i in range(4)]
    rows.append(_row("total", cells("Net Income Before Taxes", "", *nbt)))
    ni = [nbt[i] - tot["income_tax"][i] for i in range(4)]
    rows.append(_row("grand", cells("Net Income (Loss)", "", *ni)))
    summ = [{"label": "Income (period)", "value": _f(inc_p), "kind": "money"},
            {"label": "Gross profit (period)", "value": _f(gp[0]), "kind": "money"},
            {"label": "Net income (period)", "value": _f(ni[0]), "kind": "money"},
            {"label": "Net income (year to date)", "value": _f(ni[2]), "kind": "money"}]
    sub = f"Period {start.isoformat()} to {end.isoformat()}; year to date from {fys.isoformat()}"
    if has_cmp:
        sub += f"; compared with {cs.isoformat()} to {ce.isoformat()}"
    return _doc("income-statement", sub, cols, rows,
                {"start": start.isoformat(), "end": end.isoformat(), "compare": compare}, summ,
                ["Operating income is pre-tax: Mississippi contractor's tax billed on commercial contracts over $10,000 "
                 "(x 1.0362694) posts to the contractor's tax liability account, not to income.",
                 "% of income = share of operating income for the same column."])


# ----------------------------------------------------------------------------- 1.4 GL detail (the drilldown)
def gl_detail(session: Session, cid: int, p, q: dict) -> dict:
    st = _st(session, cid)
    end = _date(q.get("end"), "end") or date.today()
    start = _date(q.get("start"), "start") or _fy_start(st, end)
    if start > end:
        raise ValidationError("start must be on or before end")
    account = _int(q.get("account"), "account")
    job_id = _int(q.get("job_id"), "job_id")
    csi = (str(q.get("csi_code") or "").strip()[:2] or None)
    if csi and csi.isdigit():
        csi = csi.zfill(2)
    ct = _int(q.get("cost_type"), "cost_type")
    if ct is not None and ct not in COST_TYPE_NAMES:
        raise ValidationError("cost_type must be 1-5")
    source = (q.get("source") or "").strip().upper() or None
    if source and source not in SOURCE_NAMES:
        raise ValidationError("source must be one of: " + ", ".join(SOURCE_NAMES))
    acct_type = (q.get("account_type") or "").strip() or None
    if acct_type and acct_type not in TYPE_LABELS:
        raise ValidationError("unknown account_type")
    if not p.can("reports.financial"):                   # job-cost-only users: job cost lines only
        if not job_id:
            raise PermissionError("Pick a job: without the financial reports window you can only see job cost lines.")
        acct_type = "direct_expense"
    accts_by_id = {a.id: a for a in _accts(session, cid)}
    a = gl_svc.get_account(session, cid, account) if account else None

    def filt(qq):
        qq = qq.join(m.GlAccount, m.GlAccount.id == m.JournalLine.account_id)
        if a is not None:
            qq = qq.where(m.JournalLine.account_id == a.id)
        if job_id:
            qq = qq.where(m.JournalLine.job_id == job_id)
        if csi:
            qq = qq.where(m.JournalLine.csi_code == csi)
        if ct:
            qq = qq.where(m.JournalLine.cost_type == ct)
        if source:
            qq = qq.where(m.JournalEntry.source == source)
        if acct_type:
            qq = qq.where(m.GlAccount.account_type == acct_type)
        return qq
    sources = p.gl_sources
    beg = ZERO
    if a is not None:
        temp = a.account_type in TEMP_TYPES
        beg_from = _fy_start(st, start) if temp else None
        for ln, _e in session.execute(filt(gl_svc._line_query(cid, beg_from, start - timedelta(days=1), sources))):
            beg += _d(ln.debit) - _d(ln.credit)
    qq = filt(gl_svc._line_query(cid, start, end, sources)).order_by(m.JournalEntry.entry_date, m.JournalEntry.entry_number,
                                                                        m.JournalLine.line_no).limit(5001)
    found = list(session.execute(qq))
    more = len(found) > 5000
    found = found[:5000]
    jobs = _jobs(session, cid)
    cols = [_col("date", "Date", "date"), _col("entry", "Entry #"), _col("source", "Source"), _col("ref", "Reference"),
            _col("description", "Description")]
    if a is None:
        cols.append(_col("account", "Account"))
    cols += [_col("job", "Job"), _col("csi", "CSI division"), _col("cost_type", "Cost type"), _col("debit", "Debit", "money"),
             _col("credit", "Credit", "money")]
    if a is not None:
        cols.append(_col("balance", "Balance", "money"))
    rows, run, tdr, tcr = [], beg, ZERO, ZERO
    if a is not None:
        rows.append(_row("sub", {"date": start.isoformat(), "description": "Beginning balance", "balance": _f(beg)}))
    for ln, e in found:
        dr, cr = _d(ln.debit), _d(ln.credit)
        run += dr - cr
        tdr, tcr = tdr + dr, tcr + cr
        j = jobs.get(ln.job_id) if ln.job_id else None
        acc = accts_by_id.get(ln.account_id)
        c = {"date": e.entry_date.isoformat(), "entry": e.entry_number, "source": f"{e.source} {SOURCE_NAMES.get(e.source, '')}".strip(),
             "ref": e.source_ref, "description": ln.memo or e.description, "job": j.job_number if j else "",
             "csi": ln.csi_code or "", "cost_type": f"{ln.cost_type} {COST_TYPE_NAMES.get(ln.cost_type, '')}" if ln.cost_type else "",
             "debit": _f(dr) if dr else None, "credit": _f(cr) if cr else None}
        if a is None:
            c["account"] = f"{acc.number} {acc.short_name}" if acc else ""
        else:
            c["balance"] = _f(run)
        rows.append(_row("row", c, drill={"kind": "entry", "id": e.id} if p.can("gl.view") else None))
    tot = {"description": "Totals", "debit": _f(tdr), "credit": _f(tcr)}
    if a is not None:
        tot["balance"] = _f(run)
    rows.append(_row("grand", tot))
    bits = [f"{start.isoformat()} to {end.isoformat()}"]
    if a is not None:
        bits.append(f"account {a.number} {a.short_name}")
    if job_id:
        j = jobs.get(job_id)
        bits.append(f"job {j.job_number if j else job_id}")
    if csi:
        bits.append(f"CSI {csi}")
    if ct:
        bits.append(f"cost type {ct} {COST_TYPE_NAMES[ct]}")
    if source:
        bits.append(f"source {source}")
    if acct_type:
        bits.append(TYPE_LABELS[acct_type].lower())
    notes = ["Net change = debits - credits for the lines shown. Balance: debit balances are plain, credit balances are in (parentheses)."]
    if more:
        notes.insert(0, "Only the first 5,000 lines are shown - narrow the dates or filters.")
    if sources is not None:
        notes.insert(0, "Your security group only sees these GL sources: " + ", ".join(sorted(sources)) + ".")
    summ = [{"label": "Lines", "value": len(found), "kind": "num"}, {"label": "Net change", "value": _f(tdr - tcr), "kind": "money"}]
    params = {"start": start.isoformat(), "end": end.isoformat(), "account": account, "job_id": job_id, "csi_code": csi,
              "cost_type": ct, "source": source, "account_type": acct_type}
    return _doc("gl-detail", "; ".join(bits), cols, rows, {k: v for k, v in params.items() if v not in (None, "")}, summ, notes,
                {"jobs": _job_options(session, cid), "sources": [{"key": k, "label": v} for k, v in SOURCE_NAMES.items()],
                 "cost_types": [{"key": k, "label": v} for k, v in COST_TYPE_NAMES.items()],
                 "accounts": [{"number": x.number, "label": f"{x.number} {x.short_name}"} for x in accts_by_id.values()]
                 if p.can("reports.financial") else []})


# ----------------------------------------------------------------------------- 2.1 / 3.1 aging
def _aging(session: Session, cid: int, kind: str, q: dict) -> dict:
    from . import aia_aging
    as_of = _date(q.get("as_of"), "as_of") or date.today()
    ag = aia_aging.ap_aging(session, cid, as_of) if kind == "ap" else aia_aging.ar_aging(session, cid, as_of)
    party_key, party_label = ("vendor", "Vendor") if kind == "ap" else ("job_id", "Job")
    lbl_key = "vendor" if kind == "ap" else "job_label"
    buckets = [(b["key"], b["label"]) for b in ag["buckets"]]
    cols = [_col("party", party_label), _col("document", "Document"), _col("due", "Due", "date"), _col("days", "Days past due", "num")]
    cols += [_col(k, lbl, "money") for k, lbl in buckets]
    cols += [_col("total", "Total", "money"), _col("retainage", "Retainage", "money"), _col("total_with_retainage", "Total with retainage", "money")]
    by = defaultdict(list)
    for it in ag["items"]:
        by[it[party_key]].append(it)
    rows = []
    for g in ag["vendors" if kind == "ap" else "jobs"]:
        rows.append(_row("group", {}, label=g[lbl_key] or "-"))
        for it in sorted(by.get(g[party_key], []), key=lambda x: x["due_date"]):
            c = {"party": "", "document": f"{it['document']}" + (f" ({it['job_number']})" if kind == "ap" and it.get("job_number") else ""),
                 "due": it["due_date"], "days": it["days_past_due"], "total": it["amount"]}
            c[it["bucket"]] = it["amount"]
            rows.append(_row("row", c))
        rows.append(_row("sub", {"party": "Total", "document": g[lbl_key] or "-", **{k: g[k] or None for k, _ in buckets}, "total": g["total"],
                                 "retainage": g["retainage"] or None, "total_with_retainage": g["total_with_retainage"]}))
    t = ag["totals"]
    rows.append(_row("grand", {"party": "Totals", **{k: t[k] for k, _ in buckets}, "total": t["total"], "retainage": t["retainage"],
                               "total_with_retainage": t["total_with_retainage"]}))
    summ = [{"label": "Open", "value": t["total"], "kind": "money"}, {"label": "Past due", "value": t["past_due"], "kind": "money"},
            {"label": "Retainage", "value": t["retainage"], "kind": "money"}, {"label": "Documents", "value": t["count"], "kind": "num"}]
    return _doc("ap-aging" if kind == "ap" else "ar-aging", f"As of {as_of.isoformat()}", cols, rows, {"as_of": as_of.isoformat()},
                summ, [ag["method"]])


def ar_aging(session, cid, p, q):
    return _aging(session, cid, "ar", q)


def ap_aging(session, cid, p, q):
    return _aging(session, cid, "ap", q)


# ----------------------------------------------------------------------------- 3.2 vendor payment history
def vendor_payments(session: Session, cid: int, p, q: dict) -> dict:
    from . import payables
    end = _date(q.get("end"), "end") or date.today()
    start = _date(q.get("start"), "start") or date(end.year, 1, 1)
    if start > end:
        raise ValidationError("start must be on or before end")
    vendor = (q.get("vendor") or "").strip() or None
    inc_void = _bool(q.get("include_void"))
    reg = payables.register(session, cid, start=start, end=end, payee=vendor)
    pays = [x for x in reg["rows"] if x["kind"] != "payroll" and (inc_void or x["status"] != "void")]
    ids = [x["id"] for x in pays]
    entry = {}
    if ids:
        for eid, sid in session.execute(select(m.JournalEntry.id, m.JournalEntry.source_id).where(
                m.JournalEntry.company_id == cid, m.JournalEntry.source_type == "disbursement", m.JournalEntry.source_id.in_(ids))):
            entry[sid] = eid
    cols = [_col("date", "Date", "date"), _col("number", "Check / ref"), _col("method", "Method"), _col("cash", "Cash account"),
            _col("memo", "Memo"), _col("status", "Status"), _col("cleared", "Cleared"), _col("amount", "Amount", "money")]
    by = defaultdict(list)
    for x in pays:
        by[x["payee"] or "-"].append(x)
    rows, grand = [], ZERO
    for payee in sorted(by, key=str.lower):
        rows.append(_row("group", {}, label=payee))
        s = ZERO
        for x in sorted(by[payee], key=lambda r: (r["check_date"], r["id"])):
            if x["status"] != "void":
                s += _d(x["amount"])
            rows.append(_row("row", {"date": x["check_date"], "number": str(x["check_number"] or ""), "method": (x["method"] or "").upper(),
                                     "cash": x["cash_account"], "memo": x["memo"] or "", "status": x["status"],
                                     "cleared": "Yes" if x.get("cleared") else "", "amount": x["amount"]},
                             drill={"kind": "entry", "id": entry[x["id"]]} if x["id"] in entry and p.can("gl.view") else None))
        rows.append(_row("sub", {"date": "", "number": "Total", "memo": payee, "amount": _f(s)}))
        grand += s
    rows.append(_row("grand", {"memo": "Total paid", "amount": _f(grand)}))
    summ = [{"label": "Payments", "value": len(pays), "kind": "num"}, {"label": "Total paid", "value": _f(grand), "kind": "money"},
            {"label": "Vendors", "value": len(by), "kind": "num"}]
    return _doc("vendor-payments", f"{start.isoformat()} to {end.isoformat()}" + (f"; vendor contains '{vendor}'" if vendor else ""),
                cols, rows, {"start": start.isoformat(), "end": end.isoformat(), "vendor": vendor or "", "include_void": inc_void},
                summ, ["Vendor checks, EFTs and hand-written checks (payroll checks are on the payroll register). Void checks are "
                       "left out of totals."])


# ----------------------------------------------------------------------------- 3.3 1099 summary
def summary_1099(session: Session, cid: int, p, q: dict) -> dict:
    from . import payables
    year = _int(q.get("year"), "year") or date.today().year
    if year < 2000 or year > 2100:
        raise ValidationError("year must be 2000-2100")
    rep = payables.report_1099(session, cid, year, reveal=False)
    cols = [_col("name", "Vendor"), _col("tin", "Federal Id#"), _col("box", "Box"), _col("checks", "Checks / EFTs", "money"),
            _col("other", "Other payments", "money"), _col("adjustments", "Adjustments", "money"), _col("total", "Total", "money"),
            _col("reportable", "1099 required"), _col("warnings", "Warnings")]
    rows = [_row("row", {"name": r["name"], "tin": r["tin"] or "", "box": r["box"] or "", "checks": r["checks"],
                         "other": r["other_payments"], "adjustments": r["adjustments"] or None, "total": r["total"],
                         "reportable": "Yes" if r["reportable"] else ("Not a 1099 vendor" if not r["is_1099"] else "Under threshold"),
                         "warnings": "; ".join(r["warnings"])},
                 drill={"kind": "report", "key": "vendor-payments", "params": {"start": f"{year}-01-01", "end": f"{year}-12-31",
                                                                              "vendor": r["name"]}})
            for r in rep["rows"]]
    rows.append(_row("grand", {"name": "Reportable total", "total": rep["reportable_total"]}))
    summ = [{"label": "Threshold", "value": rep["threshold"], "kind": "money"},
            {"label": "1099s required", "value": rep["reportable_count"], "kind": "num"},
            {"label": "Reportable total", "value": rep["reportable_total"], "kind": "money"}]
    return _doc("1099-summary", f"Tax year {year}", cols, rows, {"year": year}, summ,
                [rep["note"], "Federal Id numbers are masked here; the full 1099 export is under Accounting > Vendors & 1099s."])


# ----------------------------------------------------------------------------- job cost helpers
def _gl_job_cost(session: Session, cid: int, start: date, end: date, sources=None, job_id: Optional[int] = None) -> dict:
    """Posted job cost (direct expense lines with a job) per (job, csi, cost type): debits - credits."""
    q = (select(m.JournalLine.job_id, m.JournalLine.csi_code, m.JournalLine.cost_type,
                func.sum(m.JournalLine.debit), func.sum(m.JournalLine.credit))
         .join(m.JournalEntry, m.JournalLine.entry_id == m.JournalEntry.id)
         .join(m.GlAccount, m.GlAccount.id == m.JournalLine.account_id)
         .where(m.JournalLine.company_id == cid, m.JournalLine.job_id.is_not(None), m.GlAccount.account_type == "direct_expense",
                m.JournalEntry.entry_date >= start, m.JournalEntry.entry_date <= end))
    if sources is not None:
        q = q.where(m.JournalEntry.source.in_(sorted(sources) or ["-"]))
    if job_id:
        q = q.where(m.JournalLine.job_id == job_id)
    out = defaultdict(lambda: ZERO)
    for jid, csi, ct, dr, cr in session.execute(q.group_by(m.JournalLine.job_id, m.JournalLine.csi_code, m.JournalLine.cost_type)):
        out[(jid, csi, ct)] += _d(dr or 0) - _d(cr or 0)
    return out


def _period(q: dict) -> tuple[date, date]:
    end = _date(q.get("end"), "end") or date.today()
    start = _date(q.get("start"), "start") or date(end.year, end.month, 1)
    if start > end:
        raise ValidationError("start must be on or before end")
    return start, end


def _job_list(session: Session, cid: int, status: str) -> list[m.Job]:
    if status not in ("active", "completed", "all"):
        raise ValidationError("status must be active, completed or all")
    qq = select(m.Job).where(m.Job.company_id == cid)
    if status != "all":
        qq = qq.where(m.Job.status == status)
    return list(session.scalars(qq.order_by(m.Job.job_number)))


# ----------------------------------------------------------------------------- 4.1 job cost summary
def job_cost_summary(session: Session, cid: int, p, q: dict) -> dict:
    from . import accounting
    start, end = _period(q)
    status = (q.get("status") or "active").lower()
    full = p.can("costing.full")
    gl = _gl_job_cost(session, cid, start, end, p.gl_sources)
    cols = [_col("job", "Job"), _col("name", "Name"), _col("type", "Type")]
    if full:
        cols += [_col("contract", "Contract (pre-tax)", "money"), _col("ms_tax", "MS contractor's tax", "money")]
    cols += [_col("budget", "Revised budget", "money"), _col("committed", "Committed", "money"), _col("actual", "Actual to date", "money"),
             _col("period", "Posted in period", "money"), _col("projected", "Projected final cost", "money"),
             _col("variance", "Variance", "money"), _col("used", "% of budget used", "pct")]
    if full:
        cols.append(_col("complete", "% complete", "pct"))
    keys = ("contract", "ms_tax", "budget", "committed", "actual", "period", "projected", "variance")
    T = defaultdict(lambda: ZERO)
    rows = []
    for j in _job_list(session, cid, status):
        w = accounting.job_wip(session, cid, j.id)
        per = sum((v for (jid, _c, _t), v in gl.items() if jid == j.id), ZERO)
        c = {"job": j.job_number, "name": j.name, "type": (j.project_type or "").title(), "budget": w["revised_budget"],
             "committed": w["committed"], "actual": w["actual_cost"], "period": _f(per), "projected": w["projected_final_cost"],
             "variance": _f(_d(w["revised_budget"]) - _d(w["projected_final_cost"])),
             "used": _pct(_d(w["actual_cost"]), _d(w["revised_budget"]))}
        if full:
            c.update({"contract": w["revised_contract"], "ms_tax": w["ms_contractors_tax"] if w["ms_tax_applies"] else None,
                      "complete": w["percent_complete"]})
        for k in keys:
            T[k] += _d(c.get(k) or 0)
        rows.append(_row("row", c, drill={"kind": "report", "key": "job-cost-division", "params": {"job_id": j.id, "start": start.isoformat(),
                                                                                                "end": end.isoformat()}},
                         cdrill={"period": _gl_drill(job_id=j.id, account_type="direct_expense", start=start, end=end)}))
    tot = {k: _f(T[k]) for k in keys}
    tot.update({"job": "Totals", "used": _pct(T["actual"], T["budget"])})
    if not full:
        tot.pop("contract"), tot.pop("ms_tax")
    rows.append(_row("grand", tot))
    summ = [{"label": "Jobs", "value": len(rows) - 1, "kind": "num"}, {"label": "Revised budget", "value": tot["budget"], "kind": "money"},
            {"label": "Actual to date", "value": tot["actual"], "kind": "money"}, {"label": "Committed", "value": tot["committed"], "kind": "money"}]
    notes = ["Actual to date = approved receipts / vendor bills, approved or paid sub pay apps and approved labor (the job cost ledger). "
             "Posted in period = job cost (direct expense) lines posted to the GL in the period - click it for the GL lines.",
             "Variance = revised budget - projected final cost (negative = projected over budget). Projected final cost = the larger "
             "of revised budget and actual + open commitments."]
    if full:
        notes.append("MS contractor's tax applies to commercial contracts over $10,000 only: pre-tax contract x 1.0362694. "
                     "Residential jobs and contracts of $10,000 or less show none.")
    return _doc("job-cost-summary", f"Jobs: {status}; period {start.isoformat()} to {end.isoformat()}", cols, rows,
                {"start": start.isoformat(), "end": end.isoformat(), "status": status}, summ, notes)


# ----------------------------------------------------------------------------- 4.2 job cost by CSI division / cost type
def job_cost_division(session: Session, cid: int, p, q: dict) -> dict:
    from . import accounting
    start, end = _period(q)
    jobs = _jobs(session, cid)
    job_id = _int(q.get("job_id"), "job_id")
    if not job_id:
        act = [j for j in jobs.values() if j.status == "active"] or list(jobs.values())
        if not act:
            raise ValidationError("Add a job first")
        job_id = act[0].id
    if job_id not in jobs:
        raise NotFoundError(f"Job {job_id} not found")
    job = jobs[job_id]
    led = accounting.job_ledger(session, cid, job_id)
    gl = _gl_job_cost(session, cid, start, end, p.gl_sources, job_id)
    cols = [_col("code", "Code"), _col("name", "Description"), _col("budget", "Revised budget", "money"),
            _col("committed", "Committed", "money"), _col("actual", "Actual to date", "money"), _col("period", "Posted in period", "money"),
            _col("projected", "Projected final cost", "money"), _col("variance", "Variance", "money"), _col("used", "% of budget used", "pct")]
    rows = []
    for d in led["divisions"]:
        code = d["csi_code"]
        per = sum((v for (_j, c, _t), v in gl.items() if c == code), ZERO)
        rows.append(_row("row", {"code": code, "name": d["csi_title"] or d["label"], "budget": d["revised_budget"], "committed": d["committed"],
                                 "actual": d["actual"], "period": _f(per), "projected": d["projected_final_cost"], "variance": d["variance"],
                                 "used": d["percent_spent"]},
                         drill=_gl_drill(job_id=job_id, csi_code=code, account_type="direct_expense", start=start, end=end)))
        for ctn in m.COST_TYPES:
            no = COST_TYPE_NO.get(ctn)
            a = _d(d["cost_types"].get(ctn, 0))
            pp = sum((v for (_j, c, t), v in gl.items() if c == code and t == no), ZERO)
            if a or pp:
                rows.append(_row("detail", {"code": "", "name": f"{no} {COST_TYPE_NAMES.get(no, ctn.title())}", "actual": _f(a), "period": _f(pp)},
                                 drill=_gl_drill(job_id=job_id, csi_code=code, cost_type=no, account_type="direct_expense", start=start, end=end)))
    s = led["summary"]
    per_all = sum(gl.values(), ZERO)
    rows.append(_row("grand", {"name": "Job totals", "budget": s["revised_budget"], "committed": s["committed"], "actual": s["actual"],
                               "period": _f(per_all), "projected": s["projected_final_cost"], "variance": s["projected_variance"],
                               "used": s["percent_spent"]}))
    rows.append(_row("group", {}, label="By cost type (whole job)"))
    for ctn in m.COST_TYPES:
        no = COST_TYPE_NO.get(ctn)
        x = s["cost_types"][ctn]
        pp = sum((v for (_j, _c, t), v in gl.items() if t == no), ZERO)
        if not any((x["budget"], x["committed"], x["actual"], pp)):
            continue
        rows.append(_row("row", {"code": str(no), "name": COST_TYPE_NAMES.get(no, ctn.title()), "budget": x["budget"],
                                 "committed": x["committed"], "actual": x["actual"], "period": _f(pp),
                                 "variance": _f(_d(x["budget"]) - _d(x["actual"])), "used": _pct(_d(x["actual"]), _d(x["budget"]))},
                         drill=_gl_drill(job_id=job_id, cost_type=no, account_type="direct_expense", start=start, end=end)))
    summ = [{"label": "Revised budget", "value": s["revised_budget"], "kind": "money"}, {"label": "Committed", "value": s["committed"], "kind": "money"},
            {"label": "Actual to date", "value": s["actual"], "kind": "money"}, {"label": "% of budget used", "value": s["percent_spent"], "kind": "pct"}]
    notes = ["Division rows show budget, committed and actual; the indented rows split the division's actual cost by cost type "
             "(1 Material, 2 Labor, 3 Equipment, 4 Subcontract, 5 Other). Click any row for its GL lines in the period.",
             "Cost-type variance in the whole-job section = budget - actual; budget shows by cost type only where budget lines carry a cost type."]
    if p.can("costing.full"):
        summ.insert(0, {"label": "Contract (pre-tax)", "value": s["revised_contract_pre_tax"], "kind": "money"})
        if s.get("revised_ms_tax"):
            summ.insert(1, {"label": "MS contractor's tax", "value": s["revised_ms_tax"], "kind": "money"})
        notes.append("MS contractor's tax (commercial contracts over $10,000 only): pre-tax contract x 1.0362694.")
    return _doc("job-cost-division", f"Job {job.job_number} {job.name}; period {start.isoformat()} to {end.isoformat()}", cols, rows,
                {"job_id": job_id, "start": start.isoformat(), "end": end.isoformat()}, summ, notes,
                {"jobs": _job_options(session, cid)})


# ----------------------------------------------------------------------------- 4.3 WIP schedule
def wip_schedule(session: Session, cid: int, p, q: dict) -> dict:
    from . import accounting
    today = date.today()
    as_of = _date(q.get("as_of"), "as_of") or today
    status = (q.get("status") or "active").lower()
    back = as_of < today
    if back and p.gl_sources is not None:
        raise PermissionError("A back-dated WIP schedule is built from the GL, and your security group only sees some GL sources.")
    jobs = _job_list(session, cid, status)
    cost = billed = None
    if back:
        cost = defaultdict(lambda: ZERO)
        for (jid, _c, _t), v in _gl_job_cost(session, cid, date(1900, 1, 1), as_of).items():
            cost[jid] += v
        billed = defaultdict(lambda: ZERO)
        qq = (select(m.JournalLine.job_id, func.sum(m.JournalLine.credit), func.sum(m.JournalLine.debit))
              .join(m.JournalEntry, m.JournalLine.entry_id == m.JournalEntry.id).join(m.GlAccount, m.GlAccount.id == m.JournalLine.account_id)
              .where(m.JournalLine.company_id == cid, m.JournalLine.job_id.is_not(None), m.GlAccount.account_type == "operating_income",
                     m.JournalEntry.entry_date <= as_of).group_by(m.JournalLine.job_id))
        for jid, cr, dr in session.execute(qq):
            billed[jid] += _d(cr or 0) - _d(dr or 0)
    cols = [_col("job", "Job"), _col("name", "Name"), _col("contract", "Contract (pre-tax)", "money"),
            _col("ms_tax", "MS contractor's tax", "money"), _col("est_cost", "Estimated final cost", "money"),
            _col("est_gp", "Estimated gross profit", "money"), _col("cost", "Cost to date", "money"), _col("complete", "% complete", "pct"),
            _col("earned", "Earned revenue", "money"), _col("billed", "Billed to date", "money"), _col("over", "Over billed", "money"),
            _col("under", "Under billed", "money")]
    keys = ("contract", "ms_tax", "est_cost", "est_gp", "cost", "earned", "billed", "over", "under")
    T = defaultdict(lambda: ZERO)
    rows = []
    for j in jobs:
        w = accounting.job_wip(session, cid, j.id)
        contract, projected = _d(w["revised_contract"]), _d(w["projected_final_cost"])
        actual = cost[j.id] if back else _d(w["actual_cost"])
        bill = billed[j.id] if back else _d(w["billed_to_date"])
        pct = min(actual / projected, Decimal("1")) if projected > 0 else ZERO
        earned = (contract * pct).quantize(Decimal("0.01"))
        ou = bill - earned
        c = {"job": j.job_number, "name": j.name, "contract": _f(contract), "ms_tax": w["ms_contractors_tax"] if w["ms_tax_applies"] else None,
             "est_cost": _f(projected), "est_gp": _f(contract - projected), "cost": _f(actual),
             "complete": float((pct * HUNDRED).quantize(Decimal("0.1"))), "earned": _f(earned), "billed": _f(bill),
             "over": _f(ou) if ou > 0 else None, "under": _f(-ou) if ou < 0 else None}
        for k in keys:
            T[k] += _d(c.get(k) or 0)
        rows.append(_row("row", c, drill={"kind": "report", "key": "job-cost-division", "params": {"job_id": j.id}},
                         cdrill={"cost": _gl_drill(job_id=j.id, account_type="direct_expense", start="2000-01-01", end=as_of)}))
    tot = {k: _f(T[k]) for k in keys}
    tot.update({"job": "Totals", "complete": _pct(T["cost"], T["est_cost"])})
    rows.append(_row("grand", tot))
    summ = [{"label": "Over billed (liability)", "value": tot["over"], "kind": "money"},
            {"label": "Under billed (asset)", "value": tot["under"], "kind": "money"},
            {"label": "Net over / (under)", "value": _f(T["over"] - T["under"]), "kind": "money"},
            {"label": "Estimated gross profit", "value": tot["est_gp"], "kind": "money"}]
    notes = ["Cost-to-cost % complete = cost to date / estimated final cost; earned revenue = pre-tax contract x % complete; "
             "over / under billed = billed to date - earned revenue.",
             "MS contractor's tax: commercial contracts over $10,000 only - pre-tax contract x 1.0362694. Contract, earned revenue "
             "and billings are pre-tax."]
    if back:
        notes.insert(0, f"Back-dated to {as_of.isoformat()}: cost to date and billed to date come from GL lines posted through that "
                        "date; contract and estimated final cost are today's figures.")
    else:
        notes.insert(0, "As of today: live job cost ledger and progress billing (same figures as Accounting > Progress Billing & WIP).")
    return _doc("wip-schedule", f"As of {as_of.isoformat()}; jobs: {status}", cols, rows, {"as_of": as_of.isoformat(), "status": status},
                summ, notes)


# ----------------------------------------------------------------------------- 5.1 payroll register
def payroll_register(session: Session, cid: int, p, q: dict) -> dict:
    from . import payroll
    end = _date(q.get("end"), "end") or date.today()
    start = _date(q.get("start"), "start") or date(end.year, 1, 1)
    if start > end:
        raise ValidationError("start must be on or before end")
    reg = payroll.register_report(session, cid, start, end)
    cols = [_col("date", "Check date", "date"), _col("employee", "Employee"), _col("check", "Check #"), _col("method", "Method"),
            _col("reg", "Regular hours", "num"), _col("ot", "Overtime hours", "num"), _col("gross", "Gross", "money"),
            _col("fit", "Federal tax", "money"), _col("fica", "SS + Medicare", "money"), _col("ms_wh", "MS withholding", "money"),
            _col("other", "Other deductions", "money"), _col("net", "Net", "money"), _col("er", "Employer taxes", "money")]

    def cells(x, label=None):
        return {"date": x.get("check_date", ""), "employee": label or x.get("employee", ""), "check": str(x.get("check_number") or ""),
                "method": (x.get("method") or "").upper(), "reg": x["regular_hours"], "ot": x["overtime_hours"], "gross": x["gross"],
                "fit": x["fit"], "fica": round(x["ss_ee"] + x["medicare_ee"], 2), "ms_wh": x["ms_wh"], "other": x["other_deductions"],
                "net": x["net"], "er": round(x["ss_er"] + x["medicare_er"] + x["futa"] + x["suta"], 2)}
    rows = [_row("row", cells(x)) for x in reg["rows"]]
    rows.append(_row("grand", {**cells(reg["totals"], "Totals"), "date": ""}))
    t = reg["totals"]
    summ = [{"label": "Paychecks", "value": len(reg["rows"]), "kind": "num"}, {"label": "Gross", "value": t["gross"], "kind": "money"},
            {"label": "Net", "value": t["net"], "kind": "money"}]
    return _doc("payroll-register", f"{start.isoformat()} to {end.isoformat()}", cols, rows, {"start": start.isoformat(), "end": end.isoformat()},
                summ, ["Finished paychecks only. Employer taxes = employer Social Security + Medicare + FUTA + MS unemployment. "
                       "The 941, 940, MS withholding, MS UI and W-2 reports are on the Payroll screen (5.2)."])


RUNNERS = {"trial-balance": trial_balance, "balance-sheet": balance_sheet, "income-statement": income_statement,
           "gl-detail": gl_detail, "ar-aging": ar_aging, "ap-aging": ap_aging, "vendor-payments": vendor_payments,
           "1099-summary": summary_1099, "job-cost-summary": job_cost_summary, "job-cost-division": job_cost_division,
           "wip-schedule": wip_schedule, "payroll-register": payroll_register, "budget-alerts": None}


def budget_alerts_report(session: Session, cid: int, p, q: dict) -> dict:
    """v8.28.0 4.4: every cost code at 90% / 100% of budget, counting committed cost (services/budget_alerts.py)."""
    from .budget_alerts import company_alerts
    st = (q.get("status") or "active").lower()
    d = company_alerts(session, cid, include_completed=(st == "all"))
    cols = [_col("job", "Job"), _col("code", "Cost code"), _col("level", "Alert"), _col("pct", "% of budget", "pct"),
            _col("budget", "Revised budget", "money"), _col("actual", "Actual", "money"), _col("open", "Open commitments", "money"),
            _col("exposure", "Actual + open", "money"), _col("over", "Over (under) budget", "money")]
    rows = [_row("row", {"job": a["job_number"] + " " + a["job_name"], "code": a["label"],
                         "level": "Over budget" if a["level"] == "over" else "Near (90%+)", "pct": a["percent"],
                         "budget": a["budget"], "actual": a["actual"], "open": a["open_commitments"], "exposure": a["exposure"],
                         "over": a["over_by"]},
                 drill={"kind": "report", "key": "job-cost-division", "params": {"job_id": a["job_id"]}}) for a in d["alerts"]]
    summary = [{"label": "Over budget", "value": d["over"], "kind": "num"}, {"label": "Near budget (90%+)", "value": d["near"], "kind": "num"},
               {"label": "Jobs checked", "value": d["jobs_checked"], "kind": "num"}]
    return _doc("budget-alerts", "Active jobs" if st != "all" else "All jobs", cols, rows, {"status": st}, summary,
                ["Exposure = actual cost + open (unbilled) commitments, by CSI cost code. Alerts at 90% and 100% of the revised budget."])


RUNNERS["budget-alerts"] = budget_alerts_report


def run(session: Session, cid: int, p, key: str, q: dict) -> dict:
    check(p, key)
    doc = RUNNERS[key](session, cid, p, q)
    doc["company"] = _company(session, cid)
    doc["can_print"] = p.can("reports.print")
    return doc


# ----------------------------------------------------------------------------- exports
def _cell_text(v: Any, kind: str, csv_mode: bool = False) -> str:
    if v is None or v == "":
        return ""
    if kind == "money":
        x = float(v)
        if csv_mode:
            return f"{x:.2f}"
        return f"({abs(x):,.2f})" if x < 0 else f"{x:,.2f}"
    if kind == "pct":
        return f"{float(v):.1f}" if csv_mode else f"{float(v):.1f}%"
    if kind == "num":
        x = float(v)
        return f"{x:g}" if csv_mode else (f"{x:,.2f}".rstrip("0").rstrip(".") if x != int(x) else f"{int(x):,}")
    return str(v)


def to_csv(doc: dict) -> str:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow([f"{doc['number']} {doc['title']}"])
    w.writerow([doc.get("company", ""), doc["subtitle"]])
    w.writerow([c["label"] for c in doc["columns"]])
    for r in doc["rows"]:
        if r["t"] in ("group", "group2"):
            w.writerow([r.get("label", "")])
            continue
        w.writerow([_cell_text(r["c"].get(c["key"]), c["kind"], True) for c in doc["columns"]])
    w.writerow([])
    for n in doc["notes"]:
        w.writerow([n])
    return buf.getvalue()


def _now_label() -> str:
    from zoneinfo import ZoneInfo
    t = datetime.now(timezone.utc).astimezone(ZoneInfo("America/Chicago"))
    return t.strftime("%b %d, %Y %I:%M %p ") + (t.tzname() or "CT")


def to_pdf(doc: dict) -> bytes:
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import landscape, letter
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import inch
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
    from xml.sax.saxutils import escape
    cols = doc["columns"]
    wide = len(cols) > 6
    size = landscape(letter) if wide else letter
    buf = io.BytesIO()
    margin = 0.45 * inch
    pdf = SimpleDocTemplate(buf, pagesize=size, leftMargin=margin, rightMargin=margin, topMargin=0.55 * inch, bottomMargin=0.55 * inch,
                            title=f"{doc['number']} {doc['title']}", author=doc.get("company", ""))
    fs = 7 if len(cols) > 10 else (7.5 if wide else 8.5)
    st_cell = ParagraphStyle("c", fontName="Helvetica", fontSize=fs, leading=fs + 1.5)
    st_bold = ParagraphStyle("b", parent=st_cell, fontName="Helvetica-Bold")
    st_num = ParagraphStyle("n", parent=st_cell, alignment=2)
    st_numb = ParagraphStyle("nb", parent=st_num, fontName="Helvetica-Bold")
    st_h = ParagraphStyle("h", fontName="Helvetica-Bold", fontSize=14, leading=17)
    st_s = ParagraphStyle("s", fontName="Helvetica", fontSize=8.5, leading=11, textColor=colors.HexColor("#444444"))
    st_note = ParagraphStyle("note", fontName="Helvetica", fontSize=7, leading=9, textColor=colors.HexColor("#555555"))
    avail = size[0] - 2 * margin
    weights = [2.4 if c["kind"] == "text" and c["key"] in ("name", "description", "memo", "party", "employee", "warnings") else
               (1.0 if c["kind"] in ("pct", "num", "date") else 1.3) for c in cols]
    tw = sum(weights)
    widths = [avail * w / tw for w in weights]
    head = [Paragraph(escape(c["label"]), st_numb if c["kind"] in ("money", "pct", "num") else st_bold) for c in cols]
    data, styles = [head], [("LINEBELOW", (0, 0), (-1, 0), 0.8, colors.black), ("VALIGN", (0, 0), (-1, -1), "TOP"),
                            ("TOPPADDING", (0, 0), (-1, -1), 1.5), ("BOTTOMPADDING", (0, 0), (-1, -1), 1.5),
                            ("LEFTPADDING", (0, 0), (-1, -1), 2), ("RIGHTPADDING", (0, 0), (-1, -1), 2)]
    for r in doc["rows"]:
        i = len(data)
        if r["t"] in ("group", "group2"):
            data.append([Paragraph(escape(r.get("label", "")), st_bold)] + [""] * (len(cols) - 1))
            styles += [("SPAN", (0, i), (-1, i))]
            if r["t"] == "group":
                styles.append(("BACKGROUND", (0, i), (-1, i), colors.HexColor("#eeeeee")))
            continue
        bold = r["t"] in ("sub", "total", "grand")
        row = []
        for c in cols:
            txt = escape(_cell_text(r["c"].get(c["key"]), c["kind"]))
            if c["kind"] in ("money", "pct", "num"):
                row.append(Paragraph(txt, st_numb if bold else st_num))
            else:
                ind = "&nbsp;&nbsp;&nbsp;" if r["t"] == "detail" and c is cols[1] else ""
                row.append(Paragraph(ind + txt, st_bold if bold else st_cell))
        data.append(row)
        if r["t"] in ("total", "grand"):
            styles.append(("LINEABOVE", (0, i), (-1, i), 0.6 if r["t"] == "total" else 1.0, colors.black))
        elif r["t"] == "sub":
            styles.append(("LINEABOVE", (0, i), (-1, i), 0.3, colors.HexColor("#888888")))
    tbl = Table(data, colWidths=widths, repeatRows=1)
    tbl.setStyle(TableStyle(styles))
    story = [Paragraph(escape(doc.get("company", "")), st_s), Paragraph(escape(f"{doc['number']}  {doc['title']}"), st_h),
             Paragraph(escape(doc["subtitle"]), st_s), Spacer(1, 4)]
    if doc.get("summary"):
        story.append(Paragraph(escape("   |   ".join(f"{s['label']}: {_cell_text(s['value'], s['kind'])}" for s in doc["summary"])), st_s))
    story += [Spacer(1, 6), tbl, Spacer(1, 8)]
    story += [Paragraph(escape(n), st_note) for n in doc["notes"]]
    printed = _now_label()

    def foot(canv, d):
        canv.saveState()
        canv.setFont("Helvetica", 7)
        canv.setFillColor(colors.HexColor("#555555"))
        canv.drawString(margin, 0.32 * inch, f"Contractor Ops - {doc['number']} {doc['title']} - printed {printed}")
        canv.drawRightString(size[0] - margin, 0.32 * inch, f"Page {d.page}")
        canv.restoreState()
    pdf.build(story, onFirstPage=foot, onLaterPages=foot)
    return buf.getvalue()


def file_name(doc: dict, ext: str) -> str:
    stem = "".join(ch if ch.isalnum() or ch in "-_" else "-" for ch in f"{doc['number']}-{doc['key']}-{date.today().isoformat()}")
    return f"report-{stem}.{ext}"
