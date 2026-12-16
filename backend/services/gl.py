"""Phase 27 (v8.11.0): Sage 100 Contractor-style numbered chart of accounts and general ledger.

What follows Sage 100 Contractor (help sources listed in README 'Phase 27'):
* Whole-number ledger accounts (no decimals, up to 10 digits), set out in ACCOUNT RANGES by type (1-8 General Ledger
  Setup). A 4-digit chart starts with 1 and ends with 8-9 (1000 ... 9999). Types used by Sage: cash, current assets,
  WIP assets, fixed assets, current / long-term liabilities, equity, operating income, direct expense (job cost),
  equipment expense, overhead expense, administrative expense, other income / expense.
* Cost types 1-Material, 2-Labor, 3-Equipment, 4-Subcontract, 5-Other (6-9 user defined); each direct / equipment
  expense account carries a cost type so job cost matches the GL by cost type ('Require a cost type on expense accounts').
* Controlling / dedicated accounts: Accounts Receivable and Accounts Payable take postings only from invoices, never from
  a journal transaction; their subsidiary accounts are the job (AR) and the vendor (AP).
* Double-entry journal transactions (1-3) in posting periods 1-12 of the fiscal year, period 0 for starting balances;
  closed periods refuse postings (1-6 Period / Fiscal Year Management). Balance-sheet accounts carry forward;
  income / expense accounts start each fiscal year at zero and roll into Retained Earnings.
* Cash examples straight from the Sage user guide: 1000 General Checking, 1002 Payroll Checking, 1011 Petty Cash,
  1020 Savings. The other default account NUMBERS below are a standard construction layout in Sage's ranges (Sage does
  not publish its prebuilt General Contractor list online) - flagged UNCONFIRMED, and owners can renumber before posting.

Auto-posting (subledger -> GL), run before every GL screen and from 'Post now' (idempotent; QuickBooks sync untouched):
  AR  sent / paid progress invoice ......... Dr 1110 AR (gross)            Cr 4000 Contract Income (gross)
  CR  invoice paid ......................... Dr 1000 Cash (net)            Cr 1110 AR (net) - retention stays in AR (Sage)
  AP  approved receipt / vendor bill ....... Dr 51xx-55xx by cost type     Cr cash / card / AP / reimbursement by pay method
  CD  bill / reimbursement paid ............ Dr AP or 2040                 Cr 1000 Cash
  AP  'actual' cost entry .................. Dr 51xx-55xx by cost type     Cr 2000 AP (setting cost_entry_offset)
  SC  approved / paid sub pay app .......... Dr 5400 Subcontract (gross)   Cr 2000 AP (net) + Cr 2010 Retainage Payable
  CD  sub pay app paid ..................... Dr 2000 AP (net)              Cr 1000 Cash
  PR  approved labor (timesheet) ........... Dr 5200 Direct Labor          Cr 2180 Accrued Payroll
A changed source gets a reversing entry plus a new one; a deleted / voided / un-approved source gets a reversing entry.
Phase 29 (v8.13.0) adds (each can be switched off in General Ledger Setup > options):
  PR  approved labor - burden .............. Dr 5250 Labor Burden (job / CSI) Cr 2170 Accrued Labor Burden (Phase 19 %)
  AR  AIA pay app (submitted / approved / paid) Dr 1110 AR (work + stored this period) Cr 4000 (skipped when a progress
      invoice on the same job carries the same draw number - that invoice is the billing record)
  CR  AIA pay app paid ..................... Dr 1000 Cash (current payment due) Cr 1110 AR
  AR  contractor's tax on taxable jobs ..... the tax part of each billing (gross x 0.0362694 / 1.0362694, commercial
      contracts over $10K per tax.py) is credited to 2200 MS Contractor's Tax Payable instead of 4000
  CD  check / EFT / hand-written check ...... Dr AP 2000 / 2040 / Retainage 2010 / 1-1 lines   Cr the cash account
      (vendor payments replace the old 'marked paid' CD entry for the items they pay); void = reversing entry
  CR/CD JobTread payments .................. only the parts not already posted by a paid invoice / paid bill here;
      payments on documents that never came into this app go to 1090 Startup Clearing for review
"""
from __future__ import annotations

import hashlib
import json
import threading
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Optional

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import models as m
from .operations import ConflictError, NotFoundError, ValidationError, audit
from .tax import money

ZERO = Decimal("0.00")
TYPE_LABELS = {"cash": "Cash Accounts", "current_asset": "Current Assets", "wip_asset": "WIP Assets",
               "fixed_asset": "Fixed Assets", "accum_depreciation": "Accumulated Depreciation", "other_asset": "Other Assets",
               "current_liability": "Current Liabilities", "long_term_liability": "Long Term Liabilities",
               "equity": "Equity", "operating_income": "Operating Income", "direct_expense": "Direct Expense",
               "equipment_expense": "Equipment / Shop Expense", "overhead_expense": "Overhead Expense",
               "admin_expense": "Administrative Expense", "other_income": "Other Income", "other_expense": "Other Expense",
               "income_tax": "Income Taxes"}
CREDIT_TYPES = {"accum_depreciation", "current_liability", "long_term_liability", "equity", "operating_income", "other_income"}
TEMP_TYPES = {"operating_income", "direct_expense", "equipment_expense", "overhead_expense", "admin_expense",
              "other_income", "other_expense", "income_tax"}
COST_TYPE_NO = {"material": 1, "labor": 2, "equipment": 3, "subcontract": 4, "other": 5}
COST_TYPE_NAMES = {1: "Material", 2: "Labor", 3: "Equipment", 4: "Subcontract", 5: "Other"}
SOURCE_NAMES = {"JE": "Journal", "AR": "Receivable invoice", "CR": "Cash receipt", "AP": "Payable", "CD": "Cash disbursement",
                "SC": "Subcontract pay app", "PR": "Payroll / labor"}

# Sage-style account ranges (4-digit). Low/high per type.
DEFAULT_RANGES = (("cash", 1000, 1099), ("current_asset", 1100, 1299), ("wip_asset", 1300, 1399), ("fixed_asset", 1400, 1499),
                  ("accum_depreciation", 1500, 1599), ("other_asset", 1600, 1999), ("current_liability", 2000, 2499),
                  ("long_term_liability", 2500, 2999), ("equity", 3000, 3999), ("operating_income", 4000, 4999),
                  ("direct_expense", 5000, 5999), ("equipment_expense", 6000, 6999), ("overhead_expense", 7000, 7999),
                  ("admin_expense", 8000, 8999), ("other_income", 9000, 9299), ("other_expense", 9300, 9799),
                  ("income_tax", 9800, 9999))
# number, short name, type, cost type, subsidiary, dedicated
DEFAULT_ACCOUNTS = (
    (1000, "General Checking", "cash", None, "none", False), (1002, "Payroll Checking", "cash", None, "none", False),
    (1011, "Petty Cash", "cash", None, "none", False), (1020, "Savings", "cash", None, "none", False),
    (1090, "Startup Clearing", "cash", None, "none", False),
    (1110, "Accounts Receivable", "current_asset", None, "job", True),
    (1130, "Employee Advances", "current_asset", None, "employee", False), (1150, "Prepaid Expenses", "current_asset", None, "none", False),
    (1160, "Deposits", "current_asset", None, "none", False),
    (1310, "Costs & Profits in Excess of Billings", "wip_asset", None, "job", False),
    (1410, "Vehicles", "fixed_asset", None, "none", False), (1420, "Construction Equipment", "fixed_asset", None, "none", False),
    (1430, "Office Furniture & Equipment", "fixed_asset", None, "none", False),
    (1510, "Accum. Depreciation - Vehicles", "accum_depreciation", None, "none", False),
    (1520, "Accum. Depreciation - Equipment", "accum_depreciation", None, "none", False),
    (1530, "Accum. Depreciation - Office", "accum_depreciation", None, "none", False),
    (2000, "Accounts Payable", "current_liability", None, "vendor", True),
    (2010, "Retainage Payable", "current_liability", None, "vendor", False),
    (2030, "Company Credit Card Payable", "current_liability", None, "none", False),
    (2040, "Employee Reimbursements Payable", "current_liability", None, "employee", False),
    (2110, "Federal Income Tax Withheld", "current_liability", None, "none", False),
    (2120, "FICA / Medicare Payable", "current_liability", None, "none", False),
    (2130, "FUTA Payable", "current_liability", None, "none", False), (2140, "MS SUTA Payable", "current_liability", None, "none", False),
    (2150, "MS Income Tax Withheld", "current_liability", None, "none", False),
    (2160, "Workers' Comp Payable", "current_liability", None, "none", False),
    (2170, "Accrued Labor Burden", "current_liability", None, "none", False),
    (2180, "Accrued Payroll", "current_liability", None, "none", False),
    (2190, "Other Payroll Deductions", "current_liability", None, "employee", False),
    (2200, "MS Contractor's Tax Payable", "current_liability", None, "job", False),
    (2210, "Sales / Use Tax Payable", "current_liability", None, "none", False),
    (2300, "Billings in Excess of Costs & Profits", "current_liability", None, "job", False),
    (2510, "Notes Payable - Equipment", "long_term_liability", None, "none", False),
    (2520, "Line of Credit", "long_term_liability", None, "none", False),
    (3000, "Owner's Capital / Common Stock", "equity", None, "none", False), (3100, "Owner Draws / Distributions", "equity", None, "none", False),
    (3900, "Retained Earnings", "equity", None, "none", False),
    (4000, "Contract Income", "operating_income", None, "job", False), (4100, "Time & Material Income", "operating_income", None, "job", False),
    (4900, "Discounts Earned", "operating_income", None, "none", False),
    (5100, "Direct Material", "direct_expense", 1, "job", False), (5200, "Direct Labor", "direct_expense", 2, "job", False),
    (5250, "Labor Burden (taxes & insurance)", "direct_expense", 2, "job", False),
    (5300, "Direct Equipment", "direct_expense", 3, "job", False), (5400, "Subcontract", "direct_expense", 4, "job", False),
    (5500, "Other Direct Cost", "direct_expense", 5, "job", False),
    (6100, "Equipment Repairs & Maintenance", "equipment_expense", 3, "none", False), (6200, "Fuel", "equipment_expense", 3, "none", False),
    (6300, "Shop Supplies", "equipment_expense", 1, "none", False), (6400, "Shop / Indirect Labor", "equipment_expense", 2, "none", False),
    (7100, "Vehicle Expense", "overhead_expense", None, "none", False), (7200, "Small Tools", "overhead_expense", None, "none", False),
    (7300, "General Liability Insurance", "overhead_expense", None, "none", False), (7400, "Field Supervision", "overhead_expense", None, "none", False),
    (7500, "Permits & Licenses", "overhead_expense", None, "none", False),
    (8100, "Office Salaries", "admin_expense", None, "none", False), (8200, "Rent", "admin_expense", None, "none", False),
    (8300, "Utilities", "admin_expense", None, "none", False), (8400, "Professional Fees", "admin_expense", None, "none", False),
    (8500, "Office Supplies", "admin_expense", None, "none", False), (8600, "Telephone & Internet", "admin_expense", None, "none", False),
    (8700, "Depreciation", "admin_expense", None, "none", False), (8800, "Interest Expense", "admin_expense", None, "none", False),
    (8900, "Bank Charges", "admin_expense", None, "none", False),
    (9100, "Interest Income", "other_income", None, "none", False), (9200, "Gain on Sale of Assets", "other_income", None, "none", False),
    (9400, "Other Expense", "other_expense", None, "none", False), (9900, "Income Taxes", "income_tax", None, "none", False),
)
POSTING_KEYS = {"cash": ("Cash (checking)", 1000), "petty_cash": ("Petty cash", 1011), "ar": ("Accounts receivable", 1110),
                "ap": ("Accounts payable", 2000), "retainage_payable": ("Retainage payable", 2010),
                "credit_card": ("Company credit card", 2030), "reimbursements": ("Employee reimbursements", 2040),
                "accrued_payroll": ("Accrued payroll", 2180), "contract_income": ("Contract income", 4000),
                "retained_earnings": ("Retained earnings", 3900), "direct_material": ("Direct material (cost type 1)", 5100),
                "direct_labor": ("Direct labor (cost type 2)", 5200), "direct_equipment": ("Direct equipment (cost type 3)", 5300),
                "direct_subcontract": ("Subcontract (cost type 4)", 5400), "direct_other": ("Other direct cost (cost type 5)", 5500),
                "cost_entry_offset": ("Offset for 'actual' cost entries", 2000),
                # Phase 29 (v8.13.0)
                "labor_burden": ("Labor burden (job cost)", 5250), "accrued_burden": ("Accrued labor burden", 2170),
                "contractors_tax": ("MS contractor's tax payable", 2200), "jobtread_cash": ("Cash for JobTread payments", 1000),
                "jobtread_clearing": ("JobTread payments with no matching document", 1090),
                # Phase 30 (v8.14.0): payroll
                "payroll_fit": ("Federal income tax withheld", 2110), "payroll_fica": ("FICA / Medicare payable", 2120),
                "payroll_futa": ("FUTA payable", 2130), "payroll_suta": ("MS SUTA payable", 2140),
                "payroll_ms": ("MS income tax withheld", 2150), "payroll_other_ded": ("Other payroll deductions", 2190),
                "payroll_salaries": ("Salaries and other pay (not job time)", 8100)}
NEW_ACCOUNTS_P29 = (2170, 2190)
UPGRADE_MARK = "p30"                      # bump when POSTING_KEYS / DEFAULT_ACCOUNTS gain entries for existing books
DEFAULT_OPTIONS = {"post_burden": True, "post_aia": True, "post_jobtread_payments": True, "post_contractors_tax": True}
OPTION_LABELS = {"post_burden": "Post labor burden on approved labor (Dr 5250, Cr 2170)",
                 "post_aia": "Post AIA pay applications (AR / CR)",
                 "post_jobtread_payments": "Post JobTread payments not already posted here (CR / CD)",
                 "post_contractors_tax": "Credit MS contractor's tax on taxable billings to 2200"}
CT_POSTING = {1: "direct_material", 2: "direct_labor", 3: "direct_equipment", 4: "direct_subcontract", 5: "direct_other"}
_SYNC_LOCK = threading.Lock()


_LOCAL_TZ = None


def _local_date(dt: datetime) -> date:
    """Stored timestamps are UTC (naive = UTC); the books use the Gulf Coast calendar day (America/Chicago)."""
    global _LOCAL_TZ
    if _LOCAL_TZ is None:
        from zoneinfo import ZoneInfo
        _LOCAL_TZ = ZoneInfo("America/Chicago")
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(_LOCAL_TZ).date()


def _d(v: Any) -> Decimal:
    return money(v if v is not None else 0)


def _f(v: Any) -> float:
    return float(_d(v))


def normal_of(t: str) -> str:
    return "credit" if t in CREDIT_TYPES else "debit"


# ----------------------------------------------------------------------------- setup / seed
def ensure_gl(session: Session, company_id: int) -> m.GlSettings:
    st = session.scalar(select(m.GlSettings).where(m.GlSettings.company_id == company_id))
    if st is not None:
        if UPGRADE_MARK not in (st.options or {}).get("upgraded", []):
            _upgrade_p29(session, company_id, st)
        return st
    have_ranges = {r.account_type for r in session.scalars(select(m.GlAccountRange).where(m.GlAccountRange.company_id == company_id))}
    for t, lo, hi in DEFAULT_RANGES:
        if t not in have_ranges:
            session.add(m.GlAccountRange(company_id=company_id, account_type=t, low=lo, high=hi))
    have = {a.number for a in session.scalars(select(m.GlAccount).where(m.GlAccount.company_id == company_id))}
    for num, name, t, ct, sub, ded in DEFAULT_ACCOUNTS:
        if num not in have:
            session.add(m.GlAccount(company_id=company_id, number=num, short_name=name, long_name=name, account_type=t,
                                    normal_balance=normal_of(t), cost_type=ct, subsidiary=sub, dedicated=ded, active=True))
    st = m.GlSettings(company_id=company_id, fiscal_year_end_month=12, auto_post=True,
                      posting_accounts={k: v[1] for k, v in POSTING_KEYS.items()},
                      options={**DEFAULT_OPTIONS, "upgraded": [UPGRADE_MARK]})
    session.add(st)
    session.flush()
    return st


def _upgrade_p29(session: Session, company_id: int, st: m.GlSettings) -> None:
    """One time, for books set up before v8.13.0: add the new accounts (if the number is free) and posting accounts."""
    have = {a.number for a in session.scalars(select(m.GlAccount).where(m.GlAccount.company_id == company_id))}
    for num, name, t, ct, sub, ded in DEFAULT_ACCOUNTS:
        if num in NEW_ACCOUNTS_P29 and num not in have and type_for_number(session, company_id, num) == t:
            session.add(m.GlAccount(company_id=company_id, number=num, short_name=name, long_name=name, account_type=t,
                                    normal_balance=normal_of(t), cost_type=ct, subsidiary=sub, dedicated=ded, active=True))
    pa = dict(st.posting_accounts or {})
    for k, v in POSTING_KEYS.items():
        pa.setdefault(k, v[1])
    st.posting_accounts = pa
    opts = {**DEFAULT_OPTIONS, **(st.options or {})}
    opts["upgraded"] = sorted(set(opts.get("upgraded") or []) | {UPGRADE_MARK})
    st.options = opts
    session.flush()


def options_of(st: m.GlSettings) -> dict:
    return {k: bool((st.options or {}).get(k, v)) for k, v in DEFAULT_OPTIONS.items()}


def _accounts(session: Session, company_id: int) -> dict[int, m.GlAccount]:
    return {a.number: a for a in session.scalars(select(m.GlAccount).where(m.GlAccount.company_id == company_id))}


def _ranges(session: Session, company_id: int) -> dict[str, m.GlAccountRange]:
    return {r.account_type: r for r in session.scalars(select(m.GlAccountRange).where(m.GlAccountRange.company_id == company_id))}


def type_for_number(session: Session, company_id: int, number: int) -> Optional[str]:
    for t, r in _ranges(session, company_id).items():
        if r.low <= number <= r.high:
            return t
    return None


# ----------------------------------------------------------------------------- periods
def period_of(d: date, fye_month: int) -> tuple[int, int]:
    """(fiscal year, period 1-12). The fiscal year is named for the calendar year it ends in."""
    start_month = fye_month % 12 + 1
    p = (d.month - start_month) % 12 + 1
    fy = d.year if d.month <= fye_month else d.year + 1
    if fye_month == 12:
        fy = d.year
    return fy, p


def fiscal_year_start(fy: int, fye_month: int) -> date:
    if fye_month == 12:
        return date(fy, 1, 1)
    return date(fy - 1, fye_month % 12 + 1, 1)


def period_range(fy: int, period: int, fye_month: int) -> tuple[date, date]:
    s = fiscal_year_start(fy, fye_month)
    if period <= 0:
        return s, s
    mo = s.month + period - 1
    y = s.year + (mo - 1) // 12
    mo = (mo - 1) % 12 + 1
    start = date(y, mo, 1)
    end = (date(y + (mo // 12), mo % 12 + 1, 1) - timedelta(days=1))
    return start, end


def _closed(session: Session, company_id: int) -> set[tuple[int, int]]:
    return {(p.fiscal_year, p.period) for p in session.scalars(select(m.GlPeriod).where(m.GlPeriod.company_id == company_id,
                                                                                      m.GlPeriod.closed.is_(True)))}


def _open_date(d: date, fye: int, closed: set) -> tuple[date, int, int, bool]:
    """First open posting date on or after d (auto entries dated in a closed period move to the next open period)."""
    fy, p = period_of(d, fye)
    moved = False
    for _ in range(240):
        if (fy, p) not in closed:
            return d, fy, p, moved
        _, end = period_range(fy, p, fye)
        d = end + timedelta(days=1)
        fy, p = period_of(d, fye)
        moved = True
    raise ValidationError("No open posting period found")


def list_periods(session: Session, company_id: int, fiscal_year: Optional[int] = None) -> dict:
    st = ensure_gl(session, company_id)
    fye = st.fiscal_year_end_month
    fy = fiscal_year or period_of(date.today(), fye)[0]
    closed = _closed(session, company_id)
    rows = []
    for p in range(0, 13):
        s, e = period_range(fy, p, fye)
        rows.append({"fiscal_year": fy, "period": p, "start": s.isoformat(), "end": e.isoformat(),
                     "label": "Period 0 (starting balances)" if p == 0 else f"Period {p}", "closed": (fy, p) in closed})
    cur = period_of(date.today(), fye)
    return {"fiscal_year": fy, "fiscal_year_end_month": fye, "current": {"fiscal_year": cur[0], "period": cur[1]}, "periods": rows}


def set_period(session: Session, company_id: int, fiscal_year: int, period: int, closed: bool, actor: str, channel: str = "api") -> dict:
    ensure_gl(session, company_id)
    if not (0 <= int(period) <= 12):
        raise ValidationError("period must be 0-12")
    row = session.scalar(select(m.GlPeriod).where(m.GlPeriod.company_id == company_id, m.GlPeriod.fiscal_year == fiscal_year,
                                                  m.GlPeriod.period == period))
    if closed and row is None:
        session.add(m.GlPeriod(company_id=company_id, fiscal_year=fiscal_year, period=period, closed=True, closed_by=actor))
    elif not closed and row is not None:
        session.delete(row)
    session.flush()
    audit(session, company_id, "gl.period_close" if closed else "gl.period_reopen", "gl_period", None, actor, channel,
          {"fiscal_year": fiscal_year, "period": period})
    return list_periods(session, company_id, fiscal_year)


# ----------------------------------------------------------------------------- chart of accounts
def serialize_account(a: m.GlAccount, balance: Optional[Decimal] = None, posted: bool = False) -> dict:
    out = {"id": a.id, "number": a.number, "short_name": a.short_name, "long_name": a.long_name or a.short_name,
           "account_type": a.account_type, "type_label": TYPE_LABELS.get(a.account_type, a.account_type),
           "normal_balance": a.normal_balance, "cost_type": a.cost_type,
           "cost_type_name": COST_TYPE_NAMES.get(a.cost_type) if a.cost_type else None, "subsidiary": a.subsidiary,
           "dedicated": a.dedicated, "summary_account": a.summary_account, "active": a.active, "notes": a.notes or "",
           "has_postings": posted}
    if balance is not None:
        out["balance"] = _f(balance)
    return out


def _posted_ids(session: Session, company_id: int) -> set[int]:
    return set(session.scalars(select(m.JournalLine.account_id).where(m.JournalLine.company_id == company_id).distinct()))


def chart_of_accounts(session: Session, company_id: int, include_inactive: bool = True) -> dict:
    st = ensure_gl(session, company_id)
    bal = _balances(session, company_id, None, None)
    posted = _posted_ids(session, company_id)
    accts = sorted(_accounts(session, company_id).values(), key=lambda a: a.number)
    rng = sorted(_ranges(session, company_id).values(), key=lambda r: r.low)
    return {"ranges": [{"account_type": r.account_type, "label": TYPE_LABELS.get(r.account_type, r.account_type), "low": r.low,
                        "high": r.high} for r in rng],
            "accounts": [serialize_account(a, bal.get(a.id, ZERO), a.id in posted) for a in accts if include_inactive or a.active],
            "posting_accounts": [{"key": k, "label": v[0], "number": (st.posting_accounts or {}).get(k, v[1])}
                                 for k, v in POSTING_KEYS.items()],
            "fiscal_year_end_month": st.fiscal_year_end_month, "auto_post": st.auto_post,
            "options": [{"key": k, "label": OPTION_LABELS[k], "on": v} for k, v in options_of(st).items()],
            "cost_types": [{"number": k, "name": v} for k, v in COST_TYPE_NAMES.items()]}


def _validate_account(session: Session, company_id: int, data: dict, a: Optional[m.GlAccount]) -> None:
    if "number" in data and data["number"] is not None:
        s = str(data["number"]).strip()
        if not s.isdigit() or len(s) > 10:
            raise ValidationError("Account numbers are whole numbers (no decimals), up to 10 digits")
        num = int(s)
        t = type_for_number(session, company_id, num)
        if t is None:
            raise ValidationError(f"Account {num} is outside every account range in General Ledger Setup")
        if "account_type" in data and data["account_type"] and data["account_type"] != t:
            raise ValidationError(f"Account {num} falls in the {TYPE_LABELS[t]} range, not {TYPE_LABELS.get(data['account_type'], data['account_type'])}")
        data["number"] = num
        data["account_type"] = t
    if data.get("cost_type") not in (None, ""):
        ct = int(data["cost_type"])
        if not 1 <= ct <= 9:
            raise ValidationError("Cost type must be 1-9")
        data["cost_type"] = ct
    elif "cost_type" in data:
        data["cost_type"] = None
    t = data.get("account_type") or (a.account_type if a else None)
    ct = data["cost_type"] if "cost_type" in data else (a.cost_type if a else None)
    if t in ("direct_expense", "equipment_expense") and not ct:
        raise ValidationError("Direct expense and equipment expense accounts need a cost type (1-Material ... 5-Other)")
    if data.get("subsidiary") not in (None, "none", "job", "vendor", "employee"):
        raise ValidationError("subsidiary must be none, job, vendor or employee")


def create_account(session: Session, company_id: int, data: dict, actor: str, channel: str = "api") -> dict:
    ensure_gl(session, company_id)
    data = dict(data)
    if data.get("number") in (None, ""):
        raise ValidationError("Account number is required")
    _validate_account(session, company_id, data, None)
    if data["number"] in _accounts(session, company_id):
        raise ConflictError(f"Account {data['number']} already exists")
    name = str(data.get("short_name") or "").strip()
    if not name:
        raise ValidationError("Short name is required")
    a = m.GlAccount(company_id=company_id, number=data["number"], short_name=name[:60],
                    long_name=str(data.get("long_name") or name)[:200], account_type=data["account_type"],
                    normal_balance=normal_of(data["account_type"]), cost_type=data.get("cost_type"),
                    subsidiary=data.get("subsidiary") or "none", dedicated=False, summary_account=data.get("summary_account"),
                    active=True, notes=str(data.get("notes") or ""))
    session.add(a)
    session.flush()
    audit(session, company_id, "gl.account_create", "gl_account", a.id, actor, channel, {"number": a.number, "name": a.short_name})
    return serialize_account(a)


def get_account(session: Session, company_id: int, number: int) -> m.GlAccount:
    a = _accounts(session, company_id).get(int(number))
    if a is None:
        raise NotFoundError(f"Ledger account {number} not found")
    return a


def update_account(session: Session, company_id: int, number: int, data: dict, actor: str, channel: str = "api") -> dict:
    st = ensure_gl(session, company_id)
    a = get_account(session, company_id, number)
    data = {k: v for k, v in dict(data).items() if v is not None or k in ("cost_type", "summary_account")}
    posted = a.id in _posted_ids(session, company_id)
    if "number" in data and int(data["number"]) != a.number:
        if posted:
            raise ValidationError("This account has postings: its number is locked (Sage rule). Create a new account and "
                                  "move the balance with a journal transaction.")
        if int(data["number"]) in _accounts(session, company_id):
            raise ConflictError(f"Account {data['number']} already exists")
    _validate_account(session, company_id, data, a)
    if "account_type" in data and data["account_type"] != a.account_type and posted:
        raise ValidationError("This account has postings: its type is locked")
    if data.get("active") is False and a.number in set((st.posting_accounts or {}).values()):
        raise ValidationError("This account is a posting account in General Ledger Setup - change the setup first")
    old_num = a.number
    for k in ("number", "short_name", "long_name", "account_type", "cost_type", "subsidiary", "summary_account", "active", "notes"):
        if k in data:
            setattr(a, k, data[k])
    a.normal_balance = normal_of(a.account_type)
    if old_num != a.number:                              # keep posting accounts pointing at the renumbered account
        st.posting_accounts = {k: (a.number if v == old_num else v) for k, v in (st.posting_accounts or {}).items()}
    session.flush()
    audit(session, company_id, "gl.account_update", "gl_account", a.id, actor, channel, {"number": old_num, **{k: v for k, v in data.items()}})
    return serialize_account(a, posted=posted)


def update_setup(session: Session, company_id: int, data: dict, actor: str, channel: str = "api") -> dict:
    st = ensure_gl(session, company_id)
    accts = _accounts(session, company_id)
    if data.get("posting_accounts"):
        pa = dict(st.posting_accounts or {})
        for k, v in data["posting_accounts"].items():
            if k not in POSTING_KEYS:
                raise ValidationError(f"Unknown posting account {k}")
            if int(v) not in accts or not accts[int(v)].active:
                raise ValidationError(f"Account {v} does not exist or is inactive")
            pa[k] = int(v)
        st.posting_accounts = pa
    if data.get("fiscal_year_end_month") is not None:
        mo = int(data["fiscal_year_end_month"])
        if not 1 <= mo <= 12:
            raise ValidationError("fiscal_year_end_month must be 1-12")
        if mo != st.fiscal_year_end_month and session.scalar(select(func.count(m.JournalEntry.id)).where(m.JournalEntry.company_id == company_id)):
            raise ValidationError("The fiscal year-end is locked once transactions are posted")
        st.fiscal_year_end_month = mo
    if data.get("auto_post") is not None:
        st.auto_post = bool(data["auto_post"])
    if data.get("options"):
        opts = dict(st.options or {})
        for k, v in data["options"].items():
            if k not in DEFAULT_OPTIONS:
                raise ValidationError(f"Unknown posting option {k}")
            opts[k] = bool(v)
        st.options = opts
    if data.get("ranges"):
        if session.scalar(select(func.count(m.JournalEntry.id)).where(m.JournalEntry.company_id == company_id)):
            raise ValidationError("Account ranges are locked once transactions are posted (Sage rule)")
        rng = _ranges(session, company_id)
        for r in data["ranges"]:
            row = rng.get(r["account_type"])
            if row is None:
                raise ValidationError(f"Unknown account type {r['account_type']}")
            row.low, row.high = int(r["low"]), int(r["high"])
        for a in accts.values():
            if type_for_number(session, company_id, a.number) != a.account_type:
                raise ValidationError(f"Account {a.number} would fall outside its {TYPE_LABELS[a.account_type]} range")
    session.flush()
    audit(session, company_id, "gl.setup_update", "gl_settings", st.id, actor, channel, {k: v for k, v in data.items()})
    return chart_of_accounts(session, company_id)


# ----------------------------------------------------------------------------- journal entries
def _next_number(session: Session, company_id: int) -> int:
    return (session.scalar(select(func.max(m.JournalEntry.entry_number)).where(m.JournalEntry.company_id == company_id)) or 0) + 1


def _hash(d: date, lines: list[tuple]) -> str:
    return hashlib.sha256(json.dumps([d.isoformat(), [[str(x) for x in ln] for ln in lines]]).encode()).hexdigest()


def _write_entry(session: Session, company_id: int, *, entry_date: date, source: str, lines: list[dict], description: str,
                 actor: str, source_type: Optional[str] = None, source_id: Optional[int] = None, source_ref: str = "",
                 job_id: Optional[int] = None, period: Optional[int] = None, fiscal_year: Optional[int] = None,
                 reverses: Optional[m.JournalEntry] = None, lines_hash: str = "") -> m.JournalEntry:
    st = ensure_gl(session, company_id)
    if fiscal_year is None or period is None:
        fiscal_year, period = period_of(entry_date, st.fiscal_year_end_month)
    e = m.JournalEntry(company_id=company_id, entry_number=_next_number(session, company_id), entry_date=entry_date,
                       fiscal_year=fiscal_year, period=period, source=source, source_type=source_type, source_id=source_id,
                       source_ref=source_ref[:120], job_id=job_id, description=description[:300], status="posted",
                       reverses_entry_id=reverses.id if reverses else None, lines_hash=lines_hash, created_by=actor[:120])
    for i, ln in enumerate(lines, 1):
        e.lines.append(m.JournalLine(company_id=company_id, line_no=i, account_id=ln["account_id"], debit=_d(ln.get("debit")),
                                     credit=_d(ln.get("credit")), job_id=ln.get("job_id"), csi_code=ln.get("csi_code"),
                                     cost_type=ln.get("cost_type"), subaccount=str(ln.get("subaccount") or "")[:120],
                                     memo=str(ln.get("memo") or "")[:300]))
    session.add(e)
    session.flush()
    if reverses is not None:
        reverses.reversed_by_entry_id = e.id
        reverses.status = "reversed"
    return e


def _reverse(session: Session, company_id: int, e: m.JournalEntry, actor: str, when: Optional[date] = None,
             why: str = "Reversal") -> m.JournalEntry:
    st = ensure_gl(session, company_id)
    closed = _closed(session, company_id)
    d = when or e.entry_date
    if (e.fiscal_year, e.period) in closed and when is None:
        d = date.today()
    d, fy, p, _ = _open_date(d, st.fiscal_year_end_month, closed)
    lines = [{"account_id": ln.account_id, "debit": ln.credit, "credit": ln.debit, "job_id": ln.job_id, "csi_code": ln.csi_code,
              "cost_type": ln.cost_type, "subaccount": ln.subaccount, "memo": ln.memo} for ln in e.lines]
    return _write_entry(session, company_id, entry_date=d, fiscal_year=fy, period=p, source=e.source, lines=lines,
                        description=f"{why} of JE {e.entry_number}: {e.description}", actor=actor, source_type=e.source_type,
                        source_id=e.source_id, source_ref=e.source_ref, job_id=e.job_id, reverses=e)


def create_journal_entry(session: Session, company_id: int, data: dict, actor: str, channel: str = "api") -> dict:
    """1-3 Journal Transactions: balanced debits = credits, at least two lines, open period, no dedicated (AR / AP)
    accounts, direct-expense lines need a job (Sage requires job cost on direct expense)."""
    st = ensure_gl(session, company_id)
    accts = _accounts(session, company_id)
    d = data.get("entry_date")
    d = date.fromisoformat(str(d)) if d else date.today()
    opening = bool(data.get("starting_balance"))
    fy, p = period_of(d, st.fiscal_year_end_month)
    if opening:
        p = 0
        d = fiscal_year_start(fy, st.fiscal_year_end_month)
    if (fy, p) in _closed(session, company_id):
        raise ValidationError(f"Posting period {p} of fiscal year {fy} is closed")
    raw = data.get("lines") or []
    if len(raw) < 2:
        raise ValidationError("A journal transaction needs at least two lines")
    if len(raw) > 999:
        raise ValidationError("A journal transaction can have at most 999 lines")
    jobs = {j.id: j for j in session.scalars(select(m.Job).where(m.Job.company_id == company_id))}
    lines, dr, cr = [], ZERO, ZERO
    for i, ln in enumerate(raw, 1):
        a = accts.get(int(ln.get("account") or 0))
        if a is None or not a.active:
            raise ValidationError(f"Line {i}: account {ln.get('account')} does not exist or is inactive")
        if a.dedicated:
            raise ValidationError(f"Line {i}: {a.number} {a.short_name} is a dedicated account - it only takes postings from "
                                  "invoices, not journal transactions")
        debit, credit = _d(ln.get("debit") or 0), _d(ln.get("credit") or 0)
        if debit < 0 or credit < 0 or (debit > 0 and credit > 0) or (debit == 0 and credit == 0):
            raise ValidationError(f"Line {i}: enter a debit OR a credit amount (positive)")
        job_id = ln.get("job_id")
        if job_id is not None and int(job_id) not in jobs:
            raise ValidationError(f"Line {i}: job {job_id} not found")
        if a.account_type == "direct_expense" and job_id is None:
            raise ValidationError(f"Line {i}: direct expense account {a.number} needs a job")
        csi = ln.get("csi_code")
        if csi:
            from .operations import normalize_csi_code
            csi = normalize_csi_code(csi)
        ct = ln.get("cost_type") or a.cost_type
        lines.append({"account_id": a.id, "debit": debit, "credit": credit, "job_id": int(job_id) if job_id is not None else None,
                      "csi_code": csi, "cost_type": int(ct) if ct else None,
                      "subaccount": ln.get("subaccount") or (jobs[int(job_id)].job_number if job_id is not None else ""),
                      "memo": ln.get("memo") or ""})
        dr += debit
        cr += credit
    if dr != cr:
        raise ValidationError(f"Out of balance: debits {dr} vs credits {cr}")
    desc = str(data.get("description") or ("Starting balances" if opening else "Journal transaction")).strip()
    e = _write_entry(session, company_id, entry_date=d, fiscal_year=fy, period=p, source="JE", lines=lines, description=desc,
                     actor=actor, source_ref=str(data.get("reference") or ""))
    audit(session, company_id, "gl.journal_post", "journal_entry", e.id, actor, channel,
          {"entry_number": e.entry_number, "total": str(dr)})
    return entry_detail(session, company_id, e.id)


def void_entry(session: Session, company_id: int, entry_id: int, actor: str, channel: str = "api") -> dict:
    e = _get_entry(session, company_id, entry_id)
    if e.source != "JE" or e.source_type is not None:
        raise ValidationError("Entries posted from invoices / receipts / labor reverse themselves when the source changes - "
                              "fix or void the source record instead")
    if e.status != "posted" or e.reverses_entry_id:
        raise ValidationError("Only a posted journal transaction can be voided")
    rev = _reverse(session, company_id, e, actor, why="Void")
    e.status = "void"
    audit(session, company_id, "gl.journal_void", "journal_entry", e.id, actor, channel, {"entry_number": e.entry_number,
                                                                                       "reversal": rev.entry_number})
    return entry_detail(session, company_id, rev.id)


def _get_entry(session: Session, company_id: int, entry_id: int) -> m.JournalEntry:
    e = session.get(m.JournalEntry, int(entry_id))
    if e is None or e.company_id != company_id:
        raise NotFoundError(f"Journal entry {entry_id} not found")
    return e


# ----------------------------------------------------------------------------- auto-posting from the subledgers
def _desired(session: Session, company_id: int, st: m.GlSettings) -> dict[tuple[str, int], dict]:
    pa = {**{k: v[1] for k, v in POSTING_KEYS.items()}, **(st.posting_accounts or {})}
    accts = _accounts(session, company_id)

    def A(key_or_num) -> int:
        num = pa[key_or_num] if isinstance(key_or_num, str) else key_or_num
        a = accts.get(int(num))
        if a is None:
            raise ValidationError(f"Posting account {num} ({key_or_num}) is missing from the chart of accounts")
        return a.id

    jobs = {j.id: j for j in session.scalars(select(m.Job).where(m.Job.company_id == company_id))}
    out: dict[tuple[str, int], dict] = {}
    opts = options_of(st)
    from . import payables as pay
    applied = pay.applied_map(session, company_id, posted_only=True)
    from .tax import MS_CONTRACTORS_TAX_MULTIPLIER, calculate_ms_contractors_tax
    taxable = {jid for jid, j in jobs.items()
               if calculate_ms_contractors_tax(j.pre_tax_contract_amount or 0, j.project_type or "residential").taxable}

    def income_lines(jid, gross, memo):
        """Cr 4000, less the MS contractor's tax part (Cr 2200) on taxable commercial jobs."""
        tax = ZERO
        if opts["post_contractors_tax"] and jid in taxable and gross > 0:
            tax = money(gross - gross / MS_CONTRACTORS_TAX_MULTIPLIER)
        lines = [{"account_id": A("contract_income"), "credit": gross - tax, "job_id": jid, "subaccount": jn(jid), "memo": memo}]
        if tax:
            lines.append({"account_id": A("contractors_tax"), "credit": tax, "job_id": jid, "subaccount": jn(jid),
                          "memo": "MS contractor's tax part of billing (3.5% on total incl. tax)"})
        return lines

    def add(stype, sid, d, source, ref, desc, job_id, lines):
        lines = [ln for ln in lines if _d(ln.get("debit") or 0) or _d(ln.get("credit") or 0)]
        if not lines or d is None:
            return
        key = [(ln["account_id"], _d(ln.get("debit") or 0), _d(ln.get("credit") or 0), ln.get("job_id"), ln.get("csi_code"),
                ln.get("cost_type"), ln.get("subaccount") or "") for ln in lines]
        out[(stype, sid)] = {"date": d, "source": source, "ref": ref, "desc": desc, "job_id": job_id, "lines": lines,
                             "hash": _hash(d, key)}

    def jn(jid):
        j = jobs.get(jid)
        return j.job_number if j else ""

    def exp(jid, csi, ct_name, amount, memo):
        ct = COST_TYPE_NO.get(ct_name or "material", 5)
        return {"account_id": A(CT_POSTING[ct]), "debit": amount, "job_id": jid, "csi_code": csi, "cost_type": ct,
                "subaccount": jn(jid), "memo": memo}

    # receipts + JobTread vendor bills (approved)
    for r in session.scalars(select(m.Receipt).where(m.Receipt.company_id == company_id, m.Receipt.status == "approved")):
        amt = _d(r.amount)
        if amt <= 0:
            continue
        bill = bool(r.jobtread_document_id)
        pay = "vendor_account" if bill else (r.payment_method or "other")
        credit_key = {"company_card": "credit_card", "cash": "petty_cash", "check": "cash", "vendor_account": "ap",
                      "personal_reimbursable": "reimbursements"}.get(pay, "ap")
        who = r.vendor or ""
        sub = (r.submitted_by or "") if credit_key == "reimbursements" else who
        label = "Vendor bill" if bill else "Receipt"
        add("receipt", r.id, r.receipt_date, "AP", f"{label} #{r.id}", f"{label} - {who} ({jn(r.job_id)})", r.job_id, [
            exp(r.job_id, r.csi_code, r.cost_type, amt, (r.description or who)[:300]),
            {"account_id": A(credit_key), "credit": amt, "job_id": r.job_id, "subaccount": sub, "memo": who}])
        if r.paid_date and credit_key in ("ap", "reimbursements") and applied.get(("receipt", r.id), ZERO) <= 0:
            add("receipt_payment", r.id, r.paid_date, "CD", f"{label} #{r.id} paid", f"Paid {who} ({label.lower()} #{r.id})",
                r.job_id, [{"account_id": A(credit_key), "debit": amt, "job_id": r.job_id, "subaccount": sub, "memo": who},
                           {"account_id": A("cash"), "credit": amt, "job_id": r.job_id, "memo": who}])
    # approved labor (+ Phase 29 labor burden at the Phase 19 burden %)
    bs = session.scalar(select(m.LaborBurdenSettings).where(m.LaborBurdenSettings.company_id == company_id))
    burden_pct = Decimal(str(bs.total_burden_pct)) if (bs is not None and opts["post_burden"]) else ZERO
    for t in session.scalars(select(m.TimesheetEntry).where(m.TimesheetEntry.company_id == company_id,
                                                            m.TimesheetEntry.status == "approved")):
        amt = _d(t.labor_cost)
        name = t.employee.name if t.employee else f"Crew #{t.employee_id}"
        hrs = Decimal(str(t.regular_hours or 0)) + Decimal(str(t.overtime_hours or 0))
        add("timesheet", t.id, t.work_date, "PR", f"Labor #{t.id}", f"Labor - {name}, {hrs} h ({jn(t.job_id)})", t.job_id, [
            {**exp(t.job_id, t.csi_code, "labor", amt, f"{name} {hrs} h")},
            {"account_id": A("accrued_payroll"), "credit": amt, "job_id": t.job_id, "subaccount": name, "memo": f"{name} {t.work_date}"},
            *([{"account_id": A("labor_burden"), "debit": money(amt * burden_pct / 100), "job_id": t.job_id, "csi_code": t.csi_code,
                "cost_type": 2, "subaccount": jn(t.job_id), "memo": f"Burden {burden_pct}% - {name}"},
               {"account_id": A("accrued_burden"), "credit": money(amt * burden_pct / 100), "job_id": t.job_id, "subaccount": name,
                "memo": f"Burden {burden_pct}%"}] if burden_pct > 0 else [])])
    # sub pay apps
    for dr in session.scalars(select(m.SubcontractorDraw).where(m.SubcontractorDraw.company_id == company_id,
                                                                m.SubcontractorDraw.status.in_(("approved", "paid")))):
        sub = dr.subcontract.subcontractor_name if dr.subcontract else "Subcontractor"
        gross, ret, net = _d(dr.gross_amount), _d(dr.retainage_held), _d(dr.net_payable)
        add("draw", dr.id, dr.invoice_date, "SC", f"Sub pay app #{dr.draw_number}", f"{sub} pay app #{dr.draw_number} ({jn(dr.job_id)})",
            dr.job_id, [exp(dr.job_id, dr.csi_code, "subcontract", gross, f"{sub} pay app #{dr.draw_number}"),
                        {"account_id": A("ap"), "credit": net, "job_id": dr.job_id, "subaccount": sub, "memo": "Net payable"},
                        {"account_id": A("retainage_payable"), "credit": ret, "job_id": dr.job_id, "subaccount": sub,
                         "memo": "Retainage held"}])
        if dr.status == "paid" and applied.get(("draw", dr.id), ZERO) <= 0:
            pd = (_local_date(dr.paid_at) if dr.paid_at else dr.invoice_date)
            add("draw_payment", dr.id, pd, "CD", f"Sub pay app #{dr.draw_number} paid", f"Paid {sub} pay app #{dr.draw_number}",
                dr.job_id, [{"account_id": A("ap"), "debit": net, "job_id": dr.job_id, "subaccount": sub, "memo": sub},
                            {"account_id": A("cash"), "credit": net, "job_id": dr.job_id, "memo": sub}])
    # 'actual' cost entries
    for ce in session.scalars(select(m.CostCodeEntry).where(m.CostCodeEntry.company_id == company_id,
                                                            m.CostCodeEntry.entry_kind == "actual")):
        amt = _d(ce.total_cost)
        if amt <= 0:
            continue
        d = ce.entry_date or (_local_date(ce.created_at) if ce.created_at else date.today())
        who = ce.vendor_name or ""
        add("cost_entry", ce.id, d, "AP", f"Cost entry #{ce.id}" + (f" inv {ce.invoice_number}" if ce.invoice_number else ""),
            f"{ce.description} ({jn(ce.job_id)})", ce.job_id, [
                exp(ce.job_id, ce.division_code, ce.cost_type, amt, ce.description),
                {"account_id": A("cost_entry_offset"), "credit": amt, "job_id": ce.job_id, "subaccount": who, "memo": who or ce.description}])
    # customer progress invoices
    for inv in session.scalars(select(m.CustomerInvoice).where(m.CustomerInvoice.company_id == company_id,
                                                               m.CustomerInvoice.status.in_(("sent", "paid")))):
        gross, net = _d(inv.gross_amount), _d(inv.net_amount)
        d = inv.issued_date or inv.period_end or (_local_date(inv.created_at) if inv.created_at else date.today())
        num = inv.invoice_number or f"draw {inv.draw_number}"
        add("invoice", inv.id, d, "AR", f"Invoice {num}", f"Progress billing {num} ({jn(inv.job_id)})", inv.job_id, [
            {"account_id": A("ar"), "debit": gross, "job_id": inv.job_id, "subaccount": jn(inv.job_id),
             "memo": f"Gross billed; retention {_d(inv.retainage_amount)} stays in AR"},
            *income_lines(inv.job_id, gross, f"Draw #{inv.draw_number}")])
        pays = list(session.scalars(select(m.CustomerPayment).where(
            m.CustomerPayment.company_id == company_id, m.CustomerPayment.invoice_id == inv.id,
            m.CustomerPayment.voided.is_(False))))                           # v8.55.0: partial payments / deposits
        for cp in pays:
            cash_acct = _accounts(session, company_id).get(int(cp.deposit_account or 1000))
            add("customer_payment", cp.id, cp.received_date, "CR", f"Invoice {num} payment",
                f"Payment received, invoice {num} ({cp.method}{' ' + cp.reference if cp.reference else ''})", inv.job_id, [
                    {"account_id": cash_acct.id if cash_acct is not None else A("cash"), "debit": _d(cp.amount),
                     "job_id": inv.job_id, "memo": f"Invoice {num}"},
                    {"account_id": A("ar"), "credit": _d(cp.amount), "job_id": inv.job_id, "subaccount": jn(inv.job_id),
                     "memo": "Payment received"}])
        if inv.status == "paid" and inv.paid_date and not pays:
            add("invoice_payment", inv.id, inv.paid_date, "CR", f"Invoice {num} paid", f"Payment received, invoice {num}", inv.job_id, [
                {"account_id": A("cash"), "debit": net, "job_id": inv.job_id, "memo": f"Invoice {num}"},
                {"account_id": A("ar"), "credit": net, "job_id": inv.job_id, "subaccount": jn(inv.job_id), "memo": "Net received"}])
    _desired_p29(session, company_id, opts, add, A, jn, jobs, income_lines, applied)
    from . import payroll
    payroll.gl_entries(session, company_id, add, A, jn)
    return out


def _desired_p29(session, company_id, opts, add, A, jn, jobs, income_lines, applied) -> None:
    """Phase 29 sources: AIA pay apps, checks / EFTs (CD) and their voids, JobTread payments."""
    pa_cash = {}
    accts = _accounts(session, company_id)

    def cash_id(num):
        if num not in pa_cash:
            a = accts.get(int(num))
            if a is None:
                raise ValidationError(f"Cash account {num} is missing from the chart of accounts")
            pa_cash[num] = a.id
        return pa_cash[num]

    # ---- AIA G702 pay apps (AR / CR); a progress invoice with the same draw number on the job wins
    if opts["post_aia"]:
        from .aia_aging import g702
        inv_draws = {(i.job_id, i.draw_number) for i in session.scalars(select(m.CustomerInvoice).where(
            m.CustomerInvoice.company_id == company_id, m.CustomerInvoice.status.in_(("sent", "paid"))))}
        prev_done: dict[int, Decimal] = {}
        for ap in session.scalars(select(m.AiaPayApp).where(m.AiaPayApp.company_id == company_id)
                                  .order_by(m.AiaPayApp.job_id, m.AiaPayApp.application_number, m.AiaPayApp.id)):
            if ap.status == "draft":
                continue
            g = g702(session, ap)
            done = _d(g["total_completed_stored"])
            this = done - prev_done.get(ap.job_id, ZERO)
            prev_done[ap.job_id] = done
            if (ap.job_id, ap.application_number) in inv_draws:
                continue
            try:
                d = date.fromisoformat(ap.period_to)
            except (TypeError, ValueError):
                d = _local_date(ap.created_at) if ap.created_at else date.today()
            ref = f"AIA application #{ap.application_number}"
            if this > 0:
                add("aia_pay_app", ap.id, d, "AR", ref, f"{ref} ({jn(ap.job_id)}) - work + stored this period", ap.job_id, [
                    {"account_id": A("ar"), "debit": this, "job_id": ap.job_id, "subaccount": jn(ap.job_id),
                     "memo": f"Retainage {_d(g['total_retainage'])} to date stays in AR"},
                    *income_lines(ap.job_id, this, ref)])
            due = _d(g["current_payment_due"])
            if ap.status == "paid" and due > 0:
                pd = _local_date(ap.updated_at) if ap.updated_at else d
                add("aia_pay_app_payment", ap.id, max(pd, d), "CR", f"{ref} paid", f"Payment received, {ref}", ap.job_id, [
                    {"account_id": A("cash"), "debit": due, "job_id": ap.job_id, "memo": ref},
                    {"account_id": A("ar"), "credit": due, "job_id": ap.job_id, "subaccount": jn(ap.job_id), "memo": "Current payment due"}])

    # ---- checks / EFTs / hand-written checks (CD) - posted when printed or issued; void = reversing entry
    from . import payables as pay
    apps = defaultdict(list)
    for a in session.scalars(select(m.DisbursementApplication).where(m.DisbursementApplication.company_id == company_id)):
        apps[a.disbursement_id].append(a)
    receipts = {}
    for dsb in session.scalars(select(m.Disbursement).where(m.Disbursement.company_id == company_id,
                                                            m.Disbursement.kind.in_(("ap", "gl")),
                                                            m.Disbursement.status.in_(pay.POSTED_STATUSES))):
        ref = (f"Check {dsb.check_number}" if dsb.check_number else dsb.method.upper()) + f" - {dsb.payee}"
        lines = []
        for a in apps.get(dsb.id, []):
            if a.item_type == "receipt":
                r = receipts.get(a.item_id) or session.get(m.Receipt, a.item_id)
                key = pay.receipt_credit_key(r) if r is not None else "ap"
                jid = r.job_id if r is not None else None
                lines.append({"account_id": A(key), "debit": _d(a.amount), "job_id": jid, "subaccount": dsb.payee,
                              "memo": f"Receipt / bill #{a.item_id}"})
            else:
                dr = session.get(m.SubcontractorDraw, a.item_id)
                jid = dr.job_id if dr is not None else None
                key = "ap" if a.item_type == "draw" else "retainage_payable"
                lines.append({"account_id": A(key), "debit": _d(a.amount), "job_id": jid, "subaccount": dsb.payee,
                              "memo": (f"Pay app #{dr.draw_number}" if dr else "Pay app") + (" retainage" if key != "ap" else "")})
        for ln in dsb.gl_lines or []:
            a = accts.get(int(ln["account"]))
            if a is None:
                raise ValidationError(f"Check line account {ln['account']} is missing from the chart of accounts")
            lines.append({"account_id": a.id, "debit": _d(ln["amount"]), "job_id": ln.get("job_id"), "csi_code": ln.get("csi_code"),
                          "cost_type": ln.get("cost_type"), "subaccount": jn(ln.get("job_id")) if ln.get("job_id") else dsb.payee,
                          "memo": ln.get("memo") or dsb.memo or dsb.payee})
        lines.append({"account_id": cash_id(dsb.cash_account), "credit": _d(dsb.amount), "subaccount": dsb.payee,
                      "memo": ref})
        job_id = next((ln.get("job_id") for ln in lines if ln.get("job_id")), None)
        add("disbursement", dsb.id, dsb.check_date, "CD", ref, f"{'Vendor payment' if dsb.kind == 'ap' else 'Check'} - {dsb.payee}"
            + (f" ({dsb.memo})" if dsb.memo else ""), job_id, lines)
        if dsb.status == "void" and dsb.void_date:
            rev = [{**ln, "debit": _d(ln.get("credit") or 0), "credit": _d(ln.get("debit") or 0)} for ln in lines]
            add("disbursement_void", dsb.id, dsb.void_date, "CD", ref + " VOID", f"VOID {ref}" + (f" - {dsb.void_reason}" if dsb.void_reason else ""),
                job_id, rev)

    # ---- JobTread payments: only what a paid invoice / paid bill here hasn't already posted
    if opts["post_jobtread_payments"]:
        inv_paid = {i.id for i in session.scalars(select(m.CustomerInvoice).where(m.CustomerInvoice.company_id == company_id,
                                                                                  m.CustomerInvoice.status == "paid"))}
        rec = {r.id: r for r in session.scalars(select(m.Receipt).where(m.Receipt.company_id == company_id,
                                                                        m.Receipt.jobtread_document_id.is_not(None)))}
        for p in session.scalars(select(m.ExternalPayment).where(m.ExternalPayment.company_id == company_id)):
            if not p.paid_date:
                continue
            incoming = (p.payment_type or "").lower() == "credit"
            amt = ZERO
            for ap in p.applications or []:
                ids = ap.get("local_ids") or []
                if ap.get("local_type") == "invoice" and ids and all(i in inv_paid for i in ids):
                    continue
                if ap.get("local_type") == "receipt" and ids and all(rec.get(i) is not None and rec[i].paid_date for i in ids):
                    continue
                amt += _d(ap.get("amount") or 0)
            if not p.applications:
                amt = _d(p.amount)
            if amt <= 0:
                continue
            matched = any(ap.get("local_ids") for ap in (p.applications or []))
            other = ("ar" if incoming else "ap") if matched else "jobtread_clearing"
            ref = f"JobTread payment {p.external_id}"
            jid = p.job_id
            sub = jn(jid) if jid else (p.account_name or "")
            if incoming:
                add("jobtread_payment", p.id, p.paid_date, "CR", ref, f"{ref} received" + (f" ({jn(jid)})" if jid else ""), jid, [
                    {"account_id": A("jobtread_cash"), "debit": amt, "job_id": jid, "memo": p.account_name or ref},
                    {"account_id": A(other), "credit": amt, "job_id": jid, "subaccount": sub, "memo": p.description[:300] or ref}])
            else:
                add("jobtread_payment", p.id, p.paid_date, "CD", ref, f"{ref} paid" + (f" ({jn(jid)})" if jid else ""), jid, [
                    {"account_id": A(other), "debit": amt, "job_id": jid, "subaccount": sub, "memo": p.description[:300] or ref},
                    {"account_id": A("jobtread_cash"), "credit": amt, "job_id": jid, "memo": p.account_name or ref}])


def sync_postings(session: Session, company_id: int, actor: str = "auto-post") -> dict:
    """Bring the GL in line with the subledgers. Idempotent: unchanged sources are left alone."""
    with _SYNC_LOCK:
        st = ensure_gl(session, company_id)
        if not st.auto_post:
            return {"auto_post": False, "posted": 0, "reversed": 0}
        want = _desired(session, company_id, st)
        live = {}
        for e in session.scalars(select(m.JournalEntry).where(m.JournalEntry.company_id == company_id,
                                                              m.JournalEntry.source_type.is_not(None),
                                                              m.JournalEntry.status == "posted",
                                                              m.JournalEntry.reverses_entry_id.is_(None))):
            live[(e.source_type, e.source_id)] = e
        closed = _closed(session, company_id)
        posted = reversed_ = 0
        for key, e in list(live.items()):
            w = want.get(key)
            if w is None or w["hash"] != e.lines_hash:
                _reverse(session, company_id, e, actor, why="Reversal (source changed)" if w else "Reversal (source removed)")
                reversed_ += 1
                live.pop(key)
        for key in sorted(want, key=lambda k: (want[k]["date"], k)):
            if key in live:
                continue
            w = want[key]
            d, fy, p, moved = _open_date(w["date"], st.fiscal_year_end_month, closed)
            desc = w["desc"] + (f" (dated {w['date'].isoformat()}; that period is closed)" if moved else "")
            _write_entry(session, company_id, entry_date=d, fiscal_year=fy, period=p, source=w["source"], lines=w["lines"],
                         description=desc, actor=actor, source_type=key[0], source_id=key[1], source_ref=w["ref"],
                         job_id=w["job_id"], lines_hash=w["hash"])
            posted += 1
        if posted or reversed_:
            audit(session, company_id, "gl.auto_post", "journal_entry", None, actor, "api", {"posted": posted, "reversed": reversed_})
        return {"auto_post": True, "posted": posted, "reversed": reversed_}


# ----------------------------------------------------------------------------- reports
def _line_query(company_id: int, start: Optional[date], end: Optional[date], sources: Optional[set] = None):
    q = (select(m.JournalLine, m.JournalEntry).join(m.JournalEntry, m.JournalLine.entry_id == m.JournalEntry.id)
         .where(m.JournalLine.company_id == company_id))
    if start:
        q = q.where(m.JournalEntry.entry_date >= start)
    if end:
        q = q.where(m.JournalEntry.entry_date <= end)
    if sources is not None:
        q = q.where(m.JournalEntry.source.in_(sorted(sources) or ["-"]))
    return q


def _balances(session: Session, company_id: int, start: Optional[date], end: Optional[date],
              sources: Optional[set] = None) -> dict[int, Decimal]:
    """Signed debit-positive totals per account id."""
    q = (select(m.JournalLine.account_id, func.sum(m.JournalLine.debit), func.sum(m.JournalLine.credit))
         .join(m.JournalEntry, m.JournalLine.entry_id == m.JournalEntry.id).where(m.JournalLine.company_id == company_id))
    if start:
        q = q.where(m.JournalEntry.entry_date >= start)
    if end:
        q = q.where(m.JournalEntry.entry_date <= end)
    if sources is not None:
        q = q.where(m.JournalEntry.source.in_(sorted(sources) or ["-"]))
    return {aid: _d(dr or 0) - _d(cr or 0) for aid, dr, cr in session.execute(q.group_by(m.JournalLine.account_id))}


def trial_balance(session: Session, company_id: int, as_of: Optional[date] = None, include_zero: bool = False) -> dict:
    """Balance-sheet accounts: everything through as_of. Income / expense: this fiscal year only; earlier years' net
    income is shown in Retained Earnings (Sage closes temporary accounts into Retained Earnings at year-end)."""
    st = ensure_gl(session, company_id)
    as_of = as_of or date.today()
    fy, p = period_of(as_of, st.fiscal_year_end_month)
    fy_start = fiscal_year_start(fy, st.fiscal_year_end_month)
    accts = sorted(_accounts(session, company_id).values(), key=lambda a: a.number)
    all_bal = _balances(session, company_id, None, as_of)
    prior = _balances(session, company_id, None, fy_start - timedelta(days=1))
    ytd = _balances(session, company_id, fy_start, as_of)
    prior_pl = sum((prior.get(a.id, ZERO) for a in accts if a.account_type in TEMP_TYPES), ZERO)
    re_num = (st.posting_accounts or {}).get("retained_earnings", 3900)
    rows, tdr, tcr = [], ZERO, ZERO
    for a in accts:
        bal = ytd.get(a.id, ZERO) if a.account_type in TEMP_TYPES else all_bal.get(a.id, ZERO)
        note = None
        if a.number == re_num and prior_pl:
            bal += prior_pl
            note = "Includes prior fiscal years' net income / loss"
        if not bal and not include_zero:
            continue
        dr, cr = (bal, ZERO) if bal > 0 else (ZERO, -bal)
        tdr += dr
        tcr += cr
        rows.append({"number": a.number, "name": a.short_name, "account_type": a.account_type,
                     "type_label": TYPE_LABELS.get(a.account_type, a.account_type), "debit": _f(dr), "credit": _f(cr),
                     "balance": _f(bal), "note": note,
                     "from": (fy_start if a.account_type in TEMP_TYPES else None) and fy_start.isoformat()})
    return {"as_of": as_of.isoformat(), "fiscal_year": fy, "period": p, "fiscal_year_start": fy_start.isoformat(),
            "rows": rows, "total_debit": _f(tdr), "total_credit": _f(tcr), "in_balance": tdr == tcr}


def account_inquiry(session: Session, company_id: int, number: int, start: Optional[date] = None, end: Optional[date] = None,
                    sources: Optional[set] = None, job_id: Optional[int] = None) -> dict:
    st = ensure_gl(session, company_id)
    a = get_account(session, company_id, number)
    end = end or date.today()
    fy, _ = period_of(end, st.fiscal_year_end_month)
    fy_start = fiscal_year_start(fy, st.fiscal_year_end_month)
    start = start or fy_start
    temp = a.account_type in TEMP_TYPES
    beg_from = fiscal_year_start(period_of(start, st.fiscal_year_end_month)[0], st.fiscal_year_end_month) if temp else None
    beg = ZERO
    if start:
        q = _line_query(company_id, beg_from, start - timedelta(days=1), sources).where(m.JournalLine.account_id == a.id)
        if job_id:
            q = q.where(m.JournalLine.job_id == job_id)
        for ln, _e in session.execute(q):
            beg += _d(ln.debit) - _d(ln.credit)
    q = _line_query(company_id, start, end, sources).where(m.JournalLine.account_id == a.id)
    if job_id:
        q = q.where(m.JournalLine.job_id == job_id)
    q = q.order_by(m.JournalEntry.entry_date, m.JournalEntry.entry_number, m.JournalLine.line_no)
    jobs = {j.id: j for j in session.scalars(select(m.Job).where(m.Job.company_id == company_id))}
    run, tdr, tcr, rows = beg, ZERO, ZERO, []
    for ln, e in session.execute(q):
        run += _d(ln.debit) - _d(ln.credit)
        tdr += _d(ln.debit)
        tcr += _d(ln.credit)
        j = jobs.get(ln.job_id) if ln.job_id else None
        rows.append({"entry_id": e.id, "entry_number": e.entry_number, "date": e.entry_date.isoformat(), "period": e.period,
                     "fiscal_year": e.fiscal_year, "source": e.source, "source_ref": e.source_ref, "description": e.description,
                     "memo": ln.memo, "job": f"{j.job_number} {j.name}" if j else None, "job_id": ln.job_id,
                     "csi_code": ln.csi_code, "cost_type": ln.cost_type, "subaccount": ln.subaccount,
                     "debit": _f(ln.debit), "credit": _f(ln.credit), "balance": _f(run), "status": e.status})
    return {"account": serialize_account(a), "start": start.isoformat(), "end": end.isoformat(),
            "beginning_balance": _f(beg), "total_debit": _f(tdr), "total_credit": _f(tcr), "ending_balance": _f(run),
            "net_change": _f(tdr - tcr), "rows": rows, "filtered_sources": sorted(sources) if sources is not None else None}


def journal_list(session: Session, company_id: int, start: Optional[date] = None, end: Optional[date] = None,
                 source: Optional[str] = None, q: Optional[str] = None, job_id: Optional[int] = None,
                 sources: Optional[set] = None, limit: int = 200, offset: int = 0) -> dict:
    ensure_gl(session, company_id)
    qq = select(m.JournalEntry).where(m.JournalEntry.company_id == company_id)
    if start:
        qq = qq.where(m.JournalEntry.entry_date >= start)
    if end:
        qq = qq.where(m.JournalEntry.entry_date <= end)
    if source:
        qq = qq.where(m.JournalEntry.source == source)
    if sources is not None:
        qq = qq.where(m.JournalEntry.source.in_(sorted(sources) or ["-"]))
    if job_id:
        qq = qq.where(m.JournalEntry.job_id == job_id)
    if q:
        like = f"%{q.strip()}%"
        qq = qq.where(m.JournalEntry.description.ilike(like) | m.JournalEntry.source_ref.ilike(like))
    total = session.scalar(select(func.count()).select_from(qq.subquery()))
    rows = list(session.scalars(qq.order_by(m.JournalEntry.entry_number.desc()).limit(min(int(limit), 1000)).offset(int(offset))))
    sums = {}
    if rows:
        for eid, dr in session.execute(select(m.JournalLine.entry_id, func.sum(m.JournalLine.debit))
                                       .where(m.JournalLine.entry_id.in_([r.id for r in rows])).group_by(m.JournalLine.entry_id)):
            sums[eid] = _d(dr or 0)
    return {"total": total, "rows": [{"id": e.id, "entry_number": e.entry_number, "date": e.entry_date.isoformat(),
                                      "fiscal_year": e.fiscal_year, "period": e.period, "source": e.source,
                                      "source_name": SOURCE_NAMES.get(e.source, e.source), "source_ref": e.source_ref,
                                      "description": e.description, "status": e.status, "amount": _f(sums.get(e.id, ZERO)),
                                      "reverses_entry_id": e.reverses_entry_id, "reversed_by_entry_id": e.reversed_by_entry_id}
                                     for e in rows]}


DRILL_TYPE = {"receipt": "receipt", "receipt_payment": "receipt", "timesheet": "timesheet", "draw": "draw",
              "draw_payment": "draw", "cost_entry": "cost_entry"}


def entry_detail(session: Session, company_id: int, entry_id: int, sources: Optional[set] = None) -> dict:
    e = _get_entry(session, company_id, entry_id)
    if sources is not None and e.source not in sources:
        raise NotFoundError(f"Journal entry {entry_id} not found")
    accts = {a.id: a for a in _accounts(session, company_id).values()}
    jobs = {j.id: j for j in session.scalars(select(m.Job).where(m.Job.company_id == company_id))}
    lines = []
    for ln in e.lines:
        a = accts.get(ln.account_id)
        j = jobs.get(ln.job_id) if ln.job_id else None
        lines.append({"line_no": ln.line_no, "account": a.number if a else None, "account_name": a.short_name if a else "",
                      "debit": _f(ln.debit), "credit": _f(ln.credit), "job_id": ln.job_id,
                      "job": f"{j.job_number} {j.name}" if j else None, "csi_code": ln.csi_code, "cost_type": ln.cost_type,
                      "cost_type_name": COST_TYPE_NAMES.get(ln.cost_type) if ln.cost_type else None,
                      "subaccount": ln.subaccount, "memo": ln.memo})
    num = lambda i: (session.get(m.JournalEntry, i).entry_number if i and session.get(m.JournalEntry, i) else None)
    drill = None
    if e.source_type in DRILL_TYPE and e.job_id:
        drill = {"type": DRILL_TYPE[e.source_type], "id": e.source_id, "job_id": e.job_id}
    src = None
    if e.source_type in ("invoice", "invoice_payment"):
        inv = session.get(m.CustomerInvoice, e.source_id)
        if inv is not None:
            src = {"invoice_number": inv.invoice_number, "draw_number": inv.draw_number, "gross": _f(inv.gross_amount),
                   "retainage": _f(inv.retainage_amount), "net": _f(inv.net_amount), "status": inv.status,
                   "issued_date": inv.issued_date.isoformat() if inv.issued_date else None,
                   "paid_date": inv.paid_date.isoformat() if inv.paid_date else None}
    payment = None
    if e.source_type in ("disbursement", "disbursement_void"):
        dsb = session.get(m.Disbursement, e.source_id)
        if dsb is not None:
            payment = {"id": dsb.id, "check_number": dsb.check_number, "payee": dsb.payee, "method": dsb.method,
                       "status": dsb.status, "cash_account": dsb.cash_account}
    tot = sum((_d(x["debit"]) for x in lines), ZERO)
    return {"payment": payment, "id": e.id, "entry_number": e.entry_number, "date": e.entry_date.isoformat(), "fiscal_year": e.fiscal_year,
            "period": e.period, "source": e.source, "source_name": SOURCE_NAMES.get(e.source, e.source), "source_type": e.source_type,
            "source_id": e.source_id, "source_ref": e.source_ref, "description": e.description, "status": e.status,
            "job_id": e.job_id, "created_by": e.created_by, "created_at": e.created_at.isoformat() if e.created_at else None,
            "reverses_entry_number": num(e.reverses_entry_id), "reverses_entry_id": e.reverses_entry_id,
            "reversed_by_entry_number": num(e.reversed_by_entry_id), "reversed_by_entry_id": e.reversed_by_entry_id,
            "lines": lines, "total_debit": _f(tot), "total_credit": _f(sum((_d(x["credit"]) for x in lines), ZERO)),
            "drill": drill, "invoice": src, "can_void": e.source == "JE" and e.source_type is None and e.status == "posted"
            and not e.reverses_entry_id}
