"""Phase 29 (v8.13.0): Sage 100 Contractor-style cash disbursements, vendor payments, check printing, bank
reconciliation and 1099s. Everything here posts to the general ledger through gl.sync_postings (source CD).

What follows Sage 100 Contractor (help pages listed in README 'Phase 29'):
* 4-3 Vendor Payments: 4-3-1 Set Invoices to Pay (pick approved bills / sub pay apps, full or PARTIAL amounts),
  4-3-2 Pay Vendors (one payment per vendor; pay by check, EFT or a hand-written check), 4-3-5 Report Printing (checks
  print on top-check stock with stubs; Sage's stub forms are 21-Open Stub, 22-Formatted Stub, 23-No Job Stub - here
  'formatted' (with job) or 'no_job').
* 1-1 Checks and Bank Charges: general-ledger checks itemized to any ledger accounts; a check that will be printed
  keeps a placeholder number (Sage types 0000) until it prints; hand-written checks carry the number you wrote.
* Ledger transactions are created when checks PRINT (not when they are selected); check numbers run per cash account.
* Voiding: a cleared transaction can't be voided; voiding posts a reversing transaction (dated the void date).
* 1-5 Bank Reconciliation: statement cutoff date + statement balance; clear the transactions on the statement; a
  partially done (trial) reconciliation can be saved; when it balances it is finalized and the statement balance
  rolls forward as the next beginning balance.
* 4-4 Vendors + 1099s: 1099 balances come from vendor checks and GL checks and drop when a check is voided; startup /
  adjustment amounts cover payments made outside the system.
"""
from __future__ import annotations

import csv
import io
from collections import defaultdict
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Any, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import models as m
from .operations import ConflictError, NotFoundError, ValidationError, audit
from .tax import money

ZERO = Decimal("0.00")
ITEM_TYPES = ("receipt", "draw", "retainage")
METHODS = ("check", "eft", "manual")
POSTED_STATUSES = ("printed", "issued", "void")
STUB_STYLES = ("formatted", "no_job")
DOLLAR = "$"


def _d(v: Any) -> Decimal:
    return money(v if v is not None else 0)


def _f(v: Any) -> float:
    return float(_d(v))


def local_today() -> date:
    from zoneinfo import ZoneInfo
    return datetime.now(ZoneInfo("America/Chicago")).date()


def _date(v: Any, field: str, default: Optional[date] = None) -> date:
    if v in (None, ""):
        if default is None:
            raise ValidationError(f"{field} is required")
        return default
    if isinstance(v, date):
        return v
    try:
        return date.fromisoformat(str(v)[:10])
    except ValueError:
        raise ValidationError(f"{field}: not a date ({v})")


def _key(name: str) -> str:
    return " ".join((name or "").lower().split())[:200]


def mask_tin(t: str) -> str:
    digits = "".join(ch for ch in (t or "") if ch.isdigit())
    return ("***-**-" + digits[-4:]) if len(digits) >= 4 else ""


# ============================================================================= cash accounts / check setup
def _cash_gl(session: Session, cid: int) -> dict[int, m.GlAccount]:
    from . import gl
    gl.ensure_gl(session, cid)
    return {a.number: a for a in session.scalars(select(m.GlAccount).where(m.GlAccount.company_id == cid,
                                                                          m.GlAccount.account_type == "cash"))}


def get_setup(session: Session, cid: int, number: int) -> m.CashAccountSetup:
    accts = _cash_gl(session, cid)
    if int(number) not in accts:
        raise ValidationError(f"{number} is not a cash account (Cash Accounts range 1000-1099 in the chart of accounts)")
    s = session.scalar(select(m.CashAccountSetup).where(m.CashAccountSetup.company_id == cid,
                                                        m.CashAccountSetup.account_number == int(number)))
    if s is None:
        comp = session.get(m.Company, cid)
        s = m.CashAccountSetup(company_id=cid, account_number=int(number), next_check_number=1001,
                               company_name=comp.name if comp else "", company_address="", stub_style="formatted",
                               print_check_number=True, offset_x_in=0.0, offset_y_in=0.0, bank_name="")
        session.add(s)
        session.flush()
    return s


def _setup_json(s: m.CashAccountSetup, a: Optional[m.GlAccount]) -> dict:
    return {"account": s.account_number, "name": a.short_name if a else "", "bank_name": s.bank_name,
            "next_check_number": s.next_check_number, "company_name": s.company_name, "company_address": s.company_address,
            "stub_style": s.stub_style, "print_check_number": s.print_check_number, "offset_x_in": s.offset_x_in,
            "offset_y_in": s.offset_y_in}


def cash_accounts(session: Session, cid: int) -> list[dict]:
    accts = _cash_gl(session, cid)
    from . import gl
    bal = gl._balances(session, cid, None, None)
    out = []
    for n in sorted(accts):
        a = accts[n]
        if not a.active:
            continue
        s = get_setup(session, cid, n)
        out.append({**_setup_json(s, a), "balance": _f(bal.get(a.id, ZERO)), "last_reconciled": _last_final(session, cid, n)})
    return out


def update_setup(session: Session, cid: int, number: int, data: dict, actor: str, channel: str = "api") -> dict:
    s = get_setup(session, cid, number)
    if data.get("next_check_number") not in (None, ""):
        n = int(data["next_check_number"])
        if not 1 <= n <= 99999999:
            raise ValidationError("Next check number must be 1-99999999")
        s.next_check_number = n
    for k in ("bank_name", "company_name", "company_address"):
        if k in data and data[k] is not None:
            setattr(s, k, str(data[k])[:1000])
    if data.get("stub_style"):
        if data["stub_style"] not in STUB_STYLES:
            raise ValidationError("stub_style must be formatted or no_job")
        s.stub_style = data["stub_style"]
    if data.get("print_check_number") is not None:
        s.print_check_number = bool(data["print_check_number"])
    for k in ("offset_x_in", "offset_y_in"):
        if data.get(k) not in (None, ""):
            v = float(data[k])
            if not -1 <= v <= 1:
                raise ValidationError("Alignment offsets are -1 to 1 inch")
            setattr(s, k, v)
    session.flush()
    audit(session, cid, "checks.setup", "cash_account_setup", s.id, actor, channel, {"account": s.account_number, **data})
    return _setup_json(s, _cash_gl(session, cid).get(s.account_number))


# ============================================================================= vendors (4-4) + 1099 setup
def serialize_vendor(v: m.Vendor, reveal: bool = False) -> dict:
    return {"id": v.id, "name": v.name, "legal_name": v.legal_name, "address1": v.address1, "address2": v.address2,
            "city": v.city, "state": v.state, "zip": v.zip, "email": v.email, "phone": v.phone,
            "tin": v.tin if reveal else mask_tin(v.tin), "tin_on_file": bool(v.tin), "tin_type": v.tin_type,
            "is_1099": v.is_1099, "box_1099": v.box_1099, "notes": v.notes, "active": v.active}


def address_of(v: Optional[m.Vendor]) -> str:
    if v is None:
        return ""
    city = ", ".join(x for x in (v.city, " ".join(x for x in (v.state, v.zip) if x)) if x)
    return "\n".join(x for x in (v.address1, v.address2, city) if x)


def list_vendors(session: Session, cid: int, q: Optional[str] = None, include_inactive: bool = True) -> list[dict]:
    qq = select(m.Vendor).where(m.Vendor.company_id == cid)
    if q:
        qq = qq.where(m.Vendor.name_key.like(f"%{_key(q)}%"))
    rows = session.scalars(qq.order_by(m.Vendor.name_key))
    return [serialize_vendor(v) for v in rows if include_inactive or v.active]


def get_vendor(session: Session, cid: int, vid: int) -> m.Vendor:
    v = session.get(m.Vendor, int(vid))
    if v is None or v.company_id != cid:
        raise NotFoundError(f"Vendor {vid} not found")
    return v


def vendor_by_name(session: Session, cid: int, name: str, create: bool = False, actor: str = "Office") -> Optional[m.Vendor]:
    k = _key(name)
    if not k:
        return None
    v = session.scalar(select(m.Vendor).where(m.Vendor.company_id == cid, m.Vendor.name_key == k))
    if v is None and create:
        v = m.Vendor(company_id=cid, name=" ".join(name.split())[:200], name_key=k, is_1099=False, box_1099="NEC1")
        session.add(v)
        session.flush()
        audit(session, cid, "vendor.create", "vendor", v.id, actor, "api", {"name": v.name, "auto": True})
    return v


_VENDOR_FIELDS = ("name", "legal_name", "address1", "address2", "city", "state", "zip", "email", "phone", "tin", "tin_type",
                  "is_1099", "box_1099", "notes", "active")


def _apply_vendor(session: Session, cid: int, v: m.Vendor, data: dict) -> None:
    for k in _VENDOR_FIELDS:
        if k not in data or data[k] is None:
            continue
        val = data[k]
        if k == "name":
            val = " ".join(str(val).split())[:200]
            if not val:
                raise ValidationError("Vendor name is required")
            other = session.scalar(select(m.Vendor).where(m.Vendor.company_id == cid, m.Vendor.name_key == _key(val)))
            if other is not None and other.id != v.id:
                raise ConflictError(f"Vendor '{val}' already exists")
            v.name_key = _key(val)
        elif k == "tin":
            digits = "".join(ch for ch in str(val) if ch.isdigit())
            if digits and len(digits) != 9:
                raise ValidationError("Federal Id# must have 9 digits (EIN or SSN)")
            val = digits
        elif k == "tin_type":
            val = str(val or "").strip().lower()
            if val not in ("", "ein", "ssn"):
                raise ValidationError("tin_type must be ein or ssn")
        elif k == "state":
            val = str(val).upper()[:2]
        elif k in ("is_1099", "active"):
            val = bool(val)
        elif k == "box_1099":
            if val not in ("NEC1", "MISC1", "MISC3", "MISC10"):
                raise ValidationError("1099 box must be NEC1 (nonemployee compensation), MISC1, MISC3 or MISC10")
        else:
            val = str(val)[:1000]
        setattr(v, k, val)


def create_vendor(session: Session, cid: int, data: dict, actor: str, channel: str = "api") -> dict:
    name = " ".join(str(data.get("name") or "").split())
    if not name:
        raise ValidationError("Vendor name is required")
    if vendor_by_name(session, cid, name) is not None:
        raise ConflictError(f"Vendor '{name}' already exists")
    v = m.Vendor(company_id=cid, name=name[:200], name_key=_key(name), is_1099=False, box_1099="NEC1")
    _apply_vendor(session, cid, v, data)
    session.add(v)
    session.flush()
    audit(session, cid, "vendor.create", "vendor", v.id, actor, channel, {"name": v.name})
    return serialize_vendor(v)


def update_vendor(session: Session, cid: int, vid: int, data: dict, actor: str, channel: str = "api") -> dict:
    v = get_vendor(session, cid, vid)
    _apply_vendor(session, cid, v, data)
    session.flush()
    audit(session, cid, "vendor.update", "vendor", v.id, actor, channel,
          {k: ("(changed)" if k == "tin" else val) for k, val in data.items()})
    return serialize_vendor(v)


def import_vendor_names(session: Session, cid: int, actor: str) -> dict:
    """Make a vendor record for every vendor / subcontractor name already used in receipts, bills, subs and POs."""
    names = set()
    for (n,) in session.execute(select(m.Receipt.vendor).where(m.Receipt.company_id == cid).distinct()):
        if n:
            names.add(n)
    for (n,) in session.execute(select(m.Subcontract.subcontractor_name).where(m.Subcontract.company_id == cid).distinct()):
        if n:
            names.add(n)
    for (n,) in session.execute(select(m.Commitment.vendor_name).where(m.Commitment.company_id == cid).distinct()):
        if n:
            names.add(n)
    made = 0
    for n in sorted(names):
        if vendor_by_name(session, cid, n) is None:
            vendor_by_name(session, cid, n, create=True, actor=actor)
            made += 1
    return {"created": made, "vendors": len(list_vendors(session, cid))}


# ============================================================================= payable items (4-3-1 Set Invoices to Pay)
def receipt_credit_key(r: m.Receipt) -> str:
    """Same rule the GL uses for the AP posting of a receipt / vendor bill."""
    pay = "vendor_account" if r.jobtread_document_id else (r.payment_method or "other")
    return {"company_card": "credit_card", "cash": "petty_cash", "check": "cash", "vendor_account": "ap",
            "personal_reimbursable": "reimbursements"}.get(pay, "ap")


def applied_map(session: Session, cid: int, posted_only: bool = False) -> dict[tuple[str, int], Decimal]:
    """(item_type, item_id) -> amount paid by non-void payments (open, printed or issued; posted_only = printed / issued)."""
    out: dict[tuple[str, int], Decimal] = defaultdict(lambda: ZERO)
    q = (select(m.DisbursementApplication.item_type, m.DisbursementApplication.item_id, m.DisbursementApplication.amount)
         .join(m.Disbursement, m.Disbursement.id == m.DisbursementApplication.disbursement_id)
         .where(m.DisbursementApplication.company_id == cid, m.Disbursement.status != "void"))
    if posted_only:
        q = q.where(m.Disbursement.status.in_(("printed", "issued")))
    for t, i, a in session.execute(q):
        out[(t, i)] += _d(a)
    return out


def _jobs(session: Session, cid: int) -> dict[int, m.Job]:
    return {j.id: j for j in session.scalars(select(m.Job).where(m.Job.company_id == cid))}


def open_items(session: Session, cid: int, payee: Optional[str] = None, include_retainage: bool = True,
               include_paid: bool = False) -> list[dict]:
    """Approved bills, on-account / reimbursable receipts, sub pay apps (net) and sub retainage still owed."""
    applied = applied_map(session, cid)
    jobs = _jobs(session, cid)
    rows = []

    def add(t, i, who, job_id, csi, ref, d, amount, account_key, extra=None):
        paid = applied.get((t, i), ZERO)
        open_ = amount - paid
        if open_ <= 0 and not include_paid:
            return
        if payee and _key(who) != _key(payee):
            return
        j = jobs.get(job_id)
        rows.append({"item_type": t, "item_id": i, "payee": who, "job_id": job_id, "job": f"{j.job_number} {j.name}" if j else "",
                     "job_number": j.job_number if j else "", "csi_code": csi, "reference": ref, "date": d.isoformat() if d else None,
                     "amount": _f(amount), "paid": _f(paid), "open": _f(max(open_, ZERO)), "account_key": account_key, **(extra or {})})

    for r in session.scalars(select(m.Receipt).where(m.Receipt.company_id == cid, m.Receipt.status == "approved")
                             .order_by(m.Receipt.receipt_date, m.Receipt.id)):
        key = receipt_credit_key(r)
        if key not in ("ap", "reimbursements"):
            continue
        if r.paid_date and applied.get(("receipt", r.id), ZERO) <= 0:
            continue                                         # paid outside this screen (marked paid / JobTread / QBO)
        who = (r.submitted_by or "Employee") if key == "reimbursements" else (r.vendor or "Vendor")
        label = "Vendor bill" if r.jobtread_document_id else ("Reimbursable receipt" if key == "reimbursements" else "Receipt")
        add("receipt", r.id, who, r.job_id, r.csi_code, f"{label} #{r.id}", r.receipt_date, _d(r.amount), key,
            {"description": r.description or ""})
    subs = {s.id: s for s in session.scalars(select(m.Subcontract).where(m.Subcontract.company_id == cid))}
    for dr in session.scalars(select(m.SubcontractorDraw).where(m.SubcontractorDraw.company_id == cid,
                                                                m.SubcontractorDraw.status.in_(("approved", "paid")))
                              .order_by(m.SubcontractorDraw.invoice_date, m.SubcontractorDraw.id)):
        sub = subs.get(dr.subcontract_id)
        who = sub.subcontractor_name if sub else "Subcontractor"
        if not (dr.status == "paid" and applied.get(("draw", dr.id), ZERO) <= 0):
            add("draw", dr.id, who, dr.job_id, dr.csi_code, f"Sub pay app #{dr.draw_number}", dr.invoice_date,
                _d(dr.net_payable), "ap", {"description": (sub.trade_description if sub else "") or "",
                                           "gross": _f(dr.gross_amount), "retainage_held": _f(dr.retainage_held)})
        if include_retainage and _d(dr.retainage_held) > 0:
            add("retainage", dr.id, who, dr.job_id, dr.csi_code, f"Retainage - pay app #{dr.draw_number}", dr.invoice_date,
                _d(dr.retainage_held), "retainage_payable", {"description": "Release retainage held"})
    return rows


def _item(session: Session, cid: int, t: str, i: int) -> dict:
    for row in open_items(session, cid, include_paid=True):
        if row["item_type"] == t and row["item_id"] == int(i):
            return row
    raise NotFoundError(f"No approved payable {t} #{i} (only approved bills, receipts on account / reimbursable and "
                        "approved sub pay apps can be paid)")


# ============================================================================= payments (4-3-2 Pay Vendors, 1-1 Checks)
def _gl_lines(session: Session, cid: int, lines: list) -> list[dict]:
    from . import gl
    accts = gl._accounts(session, cid)
    out = []
    for ln in lines or []:
        amt = _d(ln.get("amount"))
        if amt == 0:
            continue
        try:
            num = int(ln.get("account"))
        except (TypeError, ValueError):
            raise ValidationError("Each check line needs a ledger account number")
        a = accts.get(num)
        if a is None or not a.active:
            raise ValidationError(f"Account {num} does not exist or is inactive")
        if a.dedicated:
            raise ValidationError(f"Account {num} is a dedicated controlling account - pay bills from Vendor Payments")
        jid = int(ln["job_id"]) if ln.get("job_id") not in (None, "") else None
        if a.account_type in ("direct_expense", "wip_asset") and not jid:
            raise ValidationError(f"Account {num} is a job cost account - pick the job")
        ct = ln.get("cost_type") or a.cost_type
        out.append({"account": num, "amount": str(amt), "job_id": jid, "csi_code": (str(ln.get("csi_code") or "")[:2] or None),
                    "cost_type": int(ct) if ct else None, "memo": str(ln.get("memo") or "")[:300]})
    return out


def _used_numbers(session: Session, cid: int, account: int) -> set[int]:
    used = set()
    for n, sp in session.execute(select(m.Disbursement.check_number, m.Disbursement.spoiled_numbers)
                                 .where(m.Disbursement.company_id == cid, m.Disbursement.cash_account == account)):
        if n:
            used.add(int(n))
        for x in sp or []:
            used.add(int(x))
    return used


def create_payment(session: Session, cid: int, data: dict, actor: str, channel: str = "api") -> dict:
    """One check / EFT / hand-written check. applications = bills paid (vendor payment); gl_lines = 1-1 style lines."""
    acct = int(data.get("cash_account") or 1000)
    get_setup(session, cid, acct)
    method = data.get("method") or "check"
    if method not in METHODS:
        raise ValidationError("method must be check, eft or manual (hand-written check)")
    cdate = _date(data.get("check_date"), "check_date", local_today())
    apps_in = data.get("applications") or []
    lines = _gl_lines(session, cid, data.get("gl_lines") or [])
    if not apps_in and not lines:
        raise ValidationError("Pick at least one bill to pay or enter a check line")
    payee = " ".join(str(data.get("payee") or "").split())
    apps = []
    for a in apps_in:
        t, i = a.get("item_type"), int(a.get("item_id"))
        if t not in ITEM_TYPES:
            raise ValidationError("item_type must be receipt, draw or retainage")
        it = _item(session, cid, t, i)
        amt = _d(a.get("amount") if a.get("amount") not in (None, "") else it["open"])
        if amt <= 0:
            raise ValidationError(f"{it['reference']}: the payment amount must be more than zero")
        if amt > _d(it["open"]):
            raise ValidationError(f"{it['reference']}: {amt} is more than the {it['open']:.2f} still open")
        if payee and _key(it["payee"]) != _key(payee):
            raise ValidationError(f"{it['reference']} is owed to {it['payee']}, not {payee} - one payee per check")
        payee = payee or it["payee"]
        apps.append((t, i, amt, it))
    if not payee:
        raise ValidationError("Payee is required")
    total = sum((x[2] for x in apps), ZERO) + sum((_d(x["amount"]) for x in lines), ZERO)
    if total <= 0:
        raise ValidationError("The check total must be more than zero")
    number = None
    if method == "manual":
        try:
            number = int(data.get("check_number"))
        except (TypeError, ValueError):
            raise ValidationError("Enter the number of the hand-written check")
        if number in _used_numbers(session, cid, acct):
            raise ConflictError(f"Check {number} is already used on account {acct}")
    vendor = None
    is_emp = any(x[3]["account_key"] == "reimbursements" for x in apps)
    if not is_emp:
        vendor = (get_vendor(session, cid, data["vendor_id"]) if data.get("vendor_id") else
                  vendor_by_name(session, cid, payee, create=bool(apps), actor=actor))
    d = m.Disbursement(company_id=cid, kind="ap" if apps else "gl", cash_account=acct, check_number=number, method=method,
                       payee=payee[:200], payee_address=str(data.get("payee_address") or address_of(vendor))[:1000],
                       vendor_id=vendor.id if vendor else None, check_date=cdate, amount=total,
                       memo=str(data.get("memo") or "")[:300], status="open" if method == "check" else "issued",
                       gl_lines=lines, print_count=0, spoiled_numbers=[], created_by=actor)
    session.add(d)
    session.flush()
    for t, i, amt, it in apps:
        session.add(m.DisbursementApplication(company_id=cid, disbursement_id=d.id, item_type=t, item_id=i, amount=amt))
    session.flush()
    if d.status == "issued":
        _mark_paid(session, cid, d, actor, channel)
    audit(session, cid, "checks.create", "disbursement", d.id, actor, channel,
          {"payee": d.payee, "amount": str(total), "method": method, "cash_account": acct, "items": len(apps)})
    return serialize_payment(session, cid, d)


def pay_items(session: Session, cid: int, data: dict, actor: str, channel: str = "api") -> dict:
    """4-3-2 Pay Vendors: one payment per payee for the selected items (partial amounts allowed)."""
    items = data.get("items") or []
    if not items:
        raise ValidationError("Select the bills / pay apps to pay")
    by_payee: dict[str, list] = defaultdict(list)
    names = {}
    for x in items:
        it = _item(session, cid, x.get("item_type"), int(x.get("item_id")))
        k = _key(it["payee"])
        names[k] = it["payee"]
        by_payee[k].append({"item_type": it["item_type"], "item_id": it["item_id"],
                            "amount": x.get("amount") if x.get("amount") not in (None, "") else it["open"]})
    made = []
    for k in sorted(by_payee):
        made.append(create_payment(session, cid, {"cash_account": data.get("cash_account"), "method": data.get("method") or "check",
                                                   "check_date": data.get("check_date"), "payee": names[k],
                                                   "memo": data.get("memo") or "", "applications": by_payee[k],
                                                   "check_number": data.get("check_number") if len(by_payee) == 1 else None},
                                   actor, channel))
    return {"payments": made, "count": len(made), "total": float(sum(_d(p["amount"]) for p in made))}


def _mark_paid(session: Session, cid: int, d: m.Disbursement, actor: str, channel: str) -> None:
    """When a payment is issued and an item is now fully paid, mark the source paid (AP aging, QuickBooks status)."""
    from .contracts import set_draw_status
    applied = applied_map(session, cid)
    for a in session.scalars(select(m.DisbursementApplication).where(m.DisbursementApplication.disbursement_id == d.id)):
        if a.item_type == "receipt":
            r = session.get(m.Receipt, a.item_id)
            if r is not None and r.paid_date is None and applied.get(("receipt", r.id), ZERO) >= _d(r.amount):
                r.paid_date = d.check_date
                a.marked_paid = True
        elif a.item_type == "draw":
            dr = session.get(m.SubcontractorDraw, a.item_id)
            if dr is not None and dr.status == "approved" and applied.get(("draw", dr.id), ZERO) >= _d(dr.net_payable):
                set_draw_status(session, cid, dr.id, "paid", actor, f"Paid by check / payment #{d.id}", channel)
                a.marked_paid = True
    session.flush()


def _unmark_paid(session: Session, cid: int, d: m.Disbursement, actor: str, channel: str) -> None:
    for a in session.scalars(select(m.DisbursementApplication).where(m.DisbursementApplication.disbursement_id == d.id,
                                                                     m.DisbursementApplication.marked_paid.is_(True))):
        if a.item_type == "receipt":
            r = session.get(m.Receipt, a.item_id)
            if r is not None:
                r.paid_date = None
        elif a.item_type == "draw":
            dr = session.get(m.SubcontractorDraw, a.item_id)
            if dr is not None and dr.status == "paid":
                dr.status, dr.paid_at = "approved", None
                audit(session, cid, "draw.approved", "subcontractor_draw", dr.id, actor, channel,
                      {"from": "paid", "to": "approved", "note": f"Payment #{d.id} voided"})
        a.marked_paid = False
    session.flush()


def get_payment(session: Session, cid: int, did: int) -> m.Disbursement:
    d = session.get(m.Disbursement, int(did))
    if d is None or d.company_id != cid:
        raise NotFoundError(f"Check / payment {did} not found")
    return d


def cleared_line_for(session: Session, cid: int, d: m.Disbursement) -> bool:
    """True when the check's cash line is cleared on a FINAL bank reconciliation (Sage: cleared can't be voided)."""
    stype = "paycheck" if d.kind == "payroll" else "disbursement"
    sid = d.paycheck_id if d.kind == "payroll" else d.id
    q = (select(m.BankCleared.id).join(m.JournalLine, m.JournalLine.id == m.BankCleared.journal_line_id)
         .join(m.JournalEntry, m.JournalEntry.id == m.JournalLine.entry_id)
         .join(m.BankReconciliation, m.BankReconciliation.id == m.BankCleared.reconciliation_id)
         .where(m.BankCleared.company_id == cid, m.JournalEntry.source_type == stype, m.JournalEntry.source_id == sid,
                m.BankReconciliation.status == "final"))
    return session.scalar(q.limit(1)) is not None


def void_payment(session: Session, cid: int, did: int, data: dict, actor: str, channel: str = "api") -> dict:
    d = get_payment(session, cid, did)
    if d.kind == "payroll":
        raise ValidationError("Void a paycheck from Payroll (it reverses the payroll record too)")
    if d.status == "void":
        raise ConflictError("This check is already void")
    if d.status == "open":
        raise ValidationError("This check hasn't printed yet - delete it instead of voiding it")
    if cleared_line_for(session, cid, d):
        raise ValidationError("This check has cleared the bank on a finished reconciliation - Sage does not allow voiding "
                              "a cleared transaction")
    vd = _date(data.get("void_date"), "void_date", local_today())
    if vd < d.check_date:
        raise ValidationError("The void date can't be before the check date")
    d.status, d.void_date, d.void_reason = "void", vd, str(data.get("reason") or "")[:300]
    session.flush()
    _unmark_paid(session, cid, d, actor, channel)
    audit(session, cid, "checks.void", "disbursement", d.id, actor, channel,
          {"check_number": d.check_number, "amount": str(d.amount), "void_date": vd.isoformat(), "reason": d.void_reason})
    return serialize_payment(session, cid, d)


def delete_payment(session: Session, cid: int, did: int, actor: str, channel: str = "api") -> dict:
    d = get_payment(session, cid, did)
    if d.status != "open" or d.kind == "payroll":
        raise ValidationError("Only an unprinted check can be deleted - void a printed check instead")
    audit(session, cid, "checks.delete", "disbursement", d.id, actor, channel, {"payee": d.payee, "amount": str(d.amount)})
    session.delete(d)
    session.flush()
    return {"deleted": did}


def assign_numbers(session: Session, cid: int, ids: list[int], start: Optional[int], actor: str, channel: str = "api") -> list[m.Disbursement]:
    """Print checks: give each unprinted check the next number for its cash account and mark it printed (posts CD)."""
    ds = [get_payment(session, cid, i) for i in ids]
    if not ds:
        raise ValidationError("Pick the checks to print")
    out = []
    for d in sorted(ds, key=lambda x: (x.cash_account, _key(x.payee), x.id)):
        if d.method != "check":
            raise ValidationError(f"Payment to {d.payee} is {d.method.upper()} - nothing to print")
        if d.status == "void":
            raise ValidationError(f"Check to {d.payee} is void")
        if d.status == "printed":
            raise ValidationError(f"Check {d.check_number} to {d.payee} already printed - use Reprint")
        s = get_setup(session, cid, d.cash_account)
        used = _used_numbers(session, cid, d.cash_account)
        n = int(start) if start and not out else s.next_check_number
        while n in used:
            n += 1
        d.check_number = n
        d.status, d.print_count, d.printed_at = "printed", d.print_count + 1, datetime.now(timezone.utc)
        s.next_check_number = n + 1
        session.flush()
        _mark_paid(session, cid, d, actor, channel)
        out.append(d)
    audit(session, cid, "checks.print", "disbursement", None, actor, channel,
          {"checks": [(d.cash_account, d.check_number) for d in out]})
    return out


def reprint(session: Session, cid: int, did: int, new_number: bool, actor: str, channel: str = "api") -> m.Disbursement:
    d = get_payment(session, cid, did)
    if d.status != "printed" or d.method != "check":
        raise ValidationError("Only a printed check can be reprinted")
    if new_number:
        if cleared_line_for(session, cid, d):
            raise ValidationError("This check has cleared the bank - it can't get a new number")
        s = get_setup(session, cid, d.cash_account)
        used = _used_numbers(session, cid, d.cash_account)
        n = s.next_check_number
        while n in used:
            n += 1
        d.spoiled_numbers = list(d.spoiled_numbers or []) + [d.check_number]
        old = d.check_number
        d.check_number = n
        s.next_check_number = n + 1
    else:
        old = d.check_number
    d.print_count += 1
    d.printed_at = datetime.now(timezone.utc)
    session.flush()
    audit(session, cid, "checks.reprint", "disbursement", d.id, actor, channel,
          {"old_number": old, "new_number": d.check_number, "spoiled": bool(new_number)})
    return d


def _apps_detail(session: Session, cid: int, d: m.Disbursement) -> list[dict]:
    jobs = _jobs(session, cid)
    out = []
    for a in session.scalars(select(m.DisbursementApplication).where(m.DisbursementApplication.disbursement_id == d.id)
                             .order_by(m.DisbursementApplication.id)):
        ref, dt, job_id, desc, gross = f"{a.item_type} #{a.item_id}", None, None, "", None
        if a.item_type == "receipt":
            r = session.get(m.Receipt, a.item_id)
            if r is not None:
                ref = ("Bill" if r.jobtread_document_id else "Receipt") + f" #{r.id}"
                dt, job_id, desc, gross = r.receipt_date, r.job_id, (r.description or r.vendor or ""), _d(r.amount)
        else:
            dr = session.get(m.SubcontractorDraw, a.item_id)
            if dr is not None:
                ref = (f"Pay app #{dr.draw_number}" if a.item_type == "draw" else f"Retainage #{dr.draw_number}")
                dt, job_id = dr.invoice_date, dr.job_id
                gross = _d(dr.net_payable) if a.item_type == "draw" else _d(dr.retainage_held)
                desc = "Retainage released" if a.item_type == "retainage" else f"Gross {_f(dr.gross_amount):,.2f} less retainage"
        j = jobs.get(job_id)
        out.append({"item_type": a.item_type, "item_id": a.item_id, "reference": ref, "date": dt.isoformat() if dt else "",
                    "job_id": job_id, "job_number": j.job_number if j else "", "description": desc[:120],
                    "invoice_amount": _f(gross) if gross is not None else None, "amount": _f(a.amount)})
    return out


def serialize_payment(session: Session, cid: int, d: m.Disbursement, detail: bool = True) -> dict:
    out = {"id": d.id, "kind": d.kind, "cash_account": d.cash_account, "check_number": d.check_number, "method": d.method,
           "payee": d.payee, "payee_address": d.payee_address, "vendor_id": d.vendor_id, "employee_id": d.employee_id,
           "paycheck_id": d.paycheck_id, "check_date": d.check_date.isoformat(), "amount": _f(d.amount), "memo": d.memo,
           "status": d.status, "print_count": d.print_count, "spoiled_numbers": d.spoiled_numbers or [],
           "void_date": d.void_date.isoformat() if d.void_date else None, "void_reason": d.void_reason,
           "created_by": d.created_by}
    if detail:
        out["applications"] = _apps_detail(session, cid, d)
        out["gl_lines"] = d.gl_lines or []
        out["cleared"] = cleared_line_for(session, cid, d) if d.status != "open" else False
    return out


def register(session: Session, cid: int, cash_account: Optional[int] = None, start: Optional[date] = None,
             end: Optional[date] = None, status: Optional[str] = None, payee: Optional[str] = None,
             kind: Optional[str] = None) -> dict:
    """Check register: every check / EFT / hand-written check, newest first, with cleared status."""
    q = select(m.Disbursement).where(m.Disbursement.company_id == cid)
    if cash_account:
        q = q.where(m.Disbursement.cash_account == int(cash_account))
    if start:
        q = q.where(m.Disbursement.check_date >= start)
    if end:
        q = q.where(m.Disbursement.check_date <= end)
    if status:
        q = q.where(m.Disbursement.status == status)
    if kind:
        q = q.where(m.Disbursement.kind == kind)
    if payee:
        q = q.where(m.Disbursement.payee.ilike(f"%{payee.strip()}%"))
    rows = list(session.scalars(q.order_by(m.Disbursement.check_date.desc(), m.Disbursement.id.desc()).limit(1000)))
    cleared = _cleared_disbursements(session, cid)
    out = []
    for d in rows:
        x = serialize_payment(session, cid, d, detail=False)
        key = ("paycheck", d.paycheck_id) if d.kind == "payroll" else ("disbursement", d.id)
        x["cleared"] = key in cleared
        out.append(x)
    tot = sum((_d(x["amount"]) for x in out if x["status"] != "void"), ZERO)
    return {"rows": out, "total": _f(tot), "count": len(out),
            "unprinted": sum(1 for x in out if x["status"] == "open")}


def _cleared_disbursements(session: Session, cid: int) -> set[tuple[str, int]]:
    q = (select(m.JournalEntry.source_type, m.JournalEntry.source_id)
         .join(m.JournalLine, m.JournalLine.entry_id == m.JournalEntry.id)
         .join(m.BankCleared, m.BankCleared.journal_line_id == m.JournalLine.id)
         .join(m.BankReconciliation, m.BankReconciliation.id == m.BankCleared.reconciliation_id)
         .where(m.BankCleared.company_id == cid, m.BankReconciliation.status == "final"))
    return {(t, i) for t, i in session.execute(q)}


# ============================================================================= check printing (top-check stock)
_ONES = ["", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven", "twelve", "thirteen",
         "fourteen", "fifteen", "sixteen", "seventeen", "eighteen", "nineteen"]
_TENS = ["", "", "twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"]


def _words999(n: int) -> str:
    out = []
    if n >= 100:
        out.append(_ONES[n // 100] + " hundred")
        n %= 100
    if n >= 20:
        out.append(_TENS[n // 10] + ("-" + _ONES[n % 10] if n % 10 else ""))
    elif n:
        out.append(_ONES[n])
    return " ".join(out)


def amount_words(amount: Any) -> str:
    """1234.56 -> 'One thousand two hundred thirty-four and 56/100'."""
    a = _d(amount)
    dollars = int(a)
    cents = int((a - dollars) * 100)
    if dollars == 0:
        words = "zero"
    else:
        parts = []
        for scale, name in ((10 ** 9, "billion"), (10 ** 6, "million"), (1000, "thousand"), (1, "")):
            chunk = dollars // scale % 1000
            if chunk:
                parts.append((_words999(chunk) + (" " + name if name else "")).strip())
        words = " ".join(parts)
    return f"{words[0].upper()}{words[1:]} and {cents:02d}/100"


def check_pdf(session: Session, cid: int, disbs: list[m.Disbursement], stub_rows=None, copy: bool = False) -> bytes:
    """Standard 8.5 x 11 top-check (voucher) stock: check in the top third, two matching stubs below. The bank / MICR
    line must be pre-printed on the stock (MICR printing is not supported)."""
    from reportlab.lib.pagesizes import letter
    from reportlab.lib.units import inch
    from reportlab.pdfgen import canvas
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=letter)
    W, H = letter
    for d in disbs:
        s = get_setup(session, cid, d.cash_account)
        ox, oy = s.offset_x_in * inch, s.offset_y_in * inch
        Y = lambda top_in: H - top_in * inch - oy           # noqa: E731 - inches from the top of the sheet
        X = lambda left_in: left_in * inch + ox             # noqa: E731
        num = d.check_number or ""
        c.setFont("Helvetica-Bold", 11)
        c.drawString(X(0.5), Y(0.55), (s.company_name or "")[:60])
        c.setFont("Helvetica", 8.5)
        for k, ln in enumerate((s.company_address or "").splitlines()[:3]):
            c.drawString(X(0.5), Y(0.72 + 0.14 * k), ln[:70])
        if s.bank_name:
            c.drawCentredString(X(4.4), Y(0.55), s.bank_name[:50])
        if s.print_check_number and num:
            c.setFont("Helvetica-Bold", 11)
            c.drawRightString(X(8.0), Y(0.55), str(num))
        c.setFont("Helvetica", 9)
        c.drawString(X(6.2), Y(1.05), "DATE")
        c.setFont("Helvetica-Bold", 10)
        c.drawString(X(6.7), Y(1.05), d.check_date.strftime("%m/%d/%Y"))
        c.setFont("Helvetica", 8)
        c.drawString(X(0.5), Y(1.45), "PAY TO THE")
        c.drawString(X(0.5), Y(1.57), "ORDER OF")
        c.setFont("Helvetica-Bold", 11)
        c.drawString(X(1.35), Y(1.55), d.payee[:58])
        c.rect(X(6.55), Y(1.68), 1.45 * inch, 0.3 * inch)
        c.drawRightString(X(7.95), Y(1.58), f"**{_d(d.amount):,.2f}")
        c.setFont("Helvetica", 10)
        words = amount_words(d.amount)
        c.drawString(X(0.5), Y(1.95), (words + " " + "*" * max(0, 86 - len(words)))[:92])
        c.drawRightString(X(8.0), Y(1.95), "DOLLARS")
        addr = [d.payee] + [x for x in (d.payee_address or "").splitlines() if x.strip()][:3]
        for k, ln in enumerate(addr):                       # #10 double-window envelope position
            c.drawString(X(0.95), Y(2.3 + 0.16 * k), ln[:50])
        c.setFont("Helvetica", 8)
        if d.memo:
            c.drawString(X(0.5), Y(3.05), "MEMO  " + d.memo[:60])
        c.line(X(5.2), Y(2.95), X(8.0), Y(2.95))
        c.drawCentredString(X(6.6), Y(3.08), "AUTHORIZED SIGNATURE")
        if d.kind == "payroll" and d.method == "eft":
            c.saveState()
            c.setFont("Helvetica-Bold", 26)
            c.setFillGray(0.8)
            c.drawCentredString(W / 2, Y(2.25), "DIRECT DEPOSIT - NON-NEGOTIABLE")
            c.restoreState()
        if copy or d.status == "void":
            c.saveState()
            c.setFont("Helvetica-Bold", 60)
            c.setFillGray(0.85)
            c.drawCentredString(W / 2, Y(2.2), "VOID" if d.status == "void" else "COPY")
            c.restoreState()
        rows = stub_rows(d) if stub_rows else _stub_rows(session, cid, d, s.stub_style)
        for top in (3.5, 7.0):
            _stub(c, X, Y, top, s, d, rows)
        c.showPage()
    c.save()
    return buf.getvalue()


def _stub_rows(session: Session, cid: int, d: m.Disbursement, style: str) -> dict:
    head = ["Date", "Reference", "Job", "Description", "Invoice", "Paid"] if style == "formatted" else \
        ["Date", "Reference", "Description", "Invoice", "Paid"]
    rows = []
    for a in _apps_detail(session, cid, d):
        inv = f"{a['invoice_amount']:,.2f}" if a["invoice_amount"] is not None else ""
        r = [a["date"], a["reference"], a["job_number"], a["description"], inv, f"{a['amount']:,.2f}"]
        rows.append(r if style == "formatted" else [r[0], r[1], r[3], r[4], r[5]])
    jobs = _jobs(session, cid)
    for ln in d.gl_lines or []:
        j = jobs.get(ln.get("job_id")) if ln.get("job_id") else None
        r = [d.check_date.isoformat(), f"Acct {ln['account']}", j.job_number if j else "", ln.get("memo") or "", "",
             f"{_f(ln['amount']):,.2f}"]
        rows.append(r if style == "formatted" else [r[0], r[1], r[3], r[4], r[5]])
    return {"head": head, "rows": rows, "total": f"{_f(d.amount):,.2f}"}


def _stub(c, X, Y, top: float, s, d: m.Disbursement, rows: dict) -> None:
    c.setFont("Helvetica-Bold", 9)
    c.drawString(X(0.5), Y(top + 0.35), (s.company_name or "")[:50])
    c.drawString(X(3.6), Y(top + 0.35), d.payee[:40])
    c.drawRightString(X(8.0), Y(top + 0.35), f"Check {d.check_number or ''}   {d.check_date.strftime('%m/%d/%Y')}")
    c.setFont("Helvetica-Bold", 7.5)
    n = len(rows["head"])
    xs = rows.get("xs") or ([0.5, 1.25, 2.4, 3.1, 6.4, 7.3] if n == 6 else [0.5, 1.25, 2.4, 6.4, 7.3])
    right = set(rows.get("right") or {n - 1, n - 2})
    wide = rows.get("wide", 3 if n == 6 else 2)
    y = top + 0.6
    for k, h in enumerate(rows["head"]):
        (c.drawRightString(X(xs[k] + 0.7), Y(y), h) if k in right else c.drawString(X(xs[k]), Y(y), h))
    c.setFont("Helvetica", 7.5)
    shown = rows["rows"][:14]
    for r in shown:
        y += 0.17
        for k, v in enumerate(r):
            v = str(v if v is not None else "")
            lim = 60 if k == wide else 18
            (c.drawRightString(X(xs[k] + 0.7), Y(y), v[:lim]) if k in right else c.drawString(X(xs[k]), Y(y), v[:lim]))
    if len(rows["rows"]) > 14:
        y += 0.17
        c.drawString(X(0.5), Y(y), f"... and {len(rows['rows']) - 14} more (see the check register)")
    c.setFont("Helvetica-Bold", 8.5)
    c.drawRightString(X(8.0), Y(top + 3.2), f"{rows.get('total_label', 'Total')}  {rows['total']}")
    if d.memo:
        c.setFont("Helvetica", 7.5)
        c.drawString(X(0.5), Y(top + 3.2), ("Memo: " + d.memo)[:80])


# ============================================================================= 1099s (4-5 Vendor 1099 forms data)
def threshold_for(year: int) -> Decimal:
    """1099-NEC / MISC reporting threshold: $600 through 2025; $2,000 for payments made after Dec 31, 2025 (P.L. 119-21,
    IRS Instructions for Forms 1099-MISC and 1099-NEC). The IRS may index it for inflation from 2027 - confirm then."""
    return Decimal("600") if year <= 2025 else Decimal("2000")


def add_adjustment(session: Session, cid: int, vid: int, data: dict, actor: str, channel: str = "api") -> dict:
    v = get_vendor(session, cid, vid)
    year = int(data.get("tax_year") or local_today().year)
    amt = _d(data.get("amount"))
    if amt == 0:
        raise ValidationError("Enter the amount (negative to reduce)")
    a = m.Vendor1099Adjustment(company_id=cid, vendor_id=v.id, tax_year=year, amount=amt, note=str(data.get("note") or "")[:300],
                               created_by=actor)
    session.add(a)
    session.flush()
    audit(session, cid, "vendor.1099_adjustment", "vendor", v.id, actor, channel, {"year": year, "amount": str(amt)})
    return {"id": a.id, "vendor_id": v.id, "tax_year": year, "amount": _f(amt), "note": a.note}


def report_1099(session: Session, cid: int, year: int, reveal: bool = False) -> dict:
    from .gl import _local_date
    vendors = {v.id: v for v in session.scalars(select(m.Vendor).where(m.Vendor.company_id == cid))}
    by_key = {v.name_key: v for v in vendors.values()}
    paid: dict[int, dict] = defaultdict(lambda: {"checks": ZERO, "other": ZERO, "adjustments": ZERO, "detail": []})
    start, end = date(year, 1, 1), date(year, 12, 31)
    for d in session.scalars(select(m.Disbursement).where(m.Disbursement.company_id == cid, m.Disbursement.kind.in_(("ap", "gl")),
                                                          m.Disbursement.status.in_(("printed", "issued")),
                                                          m.Disbursement.check_date >= start, m.Disbursement.check_date <= end)):
        v = vendors.get(d.vendor_id) if d.vendor_id else by_key.get(_key(d.payee))
        if v is None:
            continue
        paid[v.id]["checks"] += _d(d.amount)
        paid[v.id]["detail"].append({"date": d.check_date.isoformat(), "ref": f"Check {d.check_number}" if d.check_number
                                     else d.method.upper(), "amount": _f(d.amount)})
    applied = applied_map(session, cid)
    subs = {s.id: s for s in session.scalars(select(m.Subcontract).where(m.Subcontract.company_id == cid))}
    for dr in session.scalars(select(m.SubcontractorDraw).where(m.SubcontractorDraw.company_id == cid,
                                                                m.SubcontractorDraw.status == "paid")):
        if applied.get(("draw", dr.id), ZERO) > 0:
            continue
        pd = _local_date(dr.paid_at) if dr.paid_at else dr.invoice_date
        sub = subs.get(dr.subcontract_id)
        v = by_key.get(_key(sub.subcontractor_name)) if sub else None
        if v is None or not (start <= pd <= end):
            continue
        paid[v.id]["other"] += _d(dr.net_payable)
        paid[v.id]["detail"].append({"date": pd.isoformat(), "ref": f"Pay app #{dr.draw_number} marked paid", "amount": _f(dr.net_payable)})
    for r in session.scalars(select(m.Receipt).where(m.Receipt.company_id == cid, m.Receipt.status == "approved",
                                                     m.Receipt.paid_date >= start, m.Receipt.paid_date <= end)):
        if applied.get(("receipt", r.id), ZERO) > 0 or receipt_credit_key(r) != "ap":
            continue
        v = by_key.get(_key(r.vendor))
        if v is None:
            continue
        paid[v.id]["other"] += _d(r.amount)
        paid[v.id]["detail"].append({"date": r.paid_date.isoformat(), "ref": f"Bill #{r.id} marked paid", "amount": _f(r.amount)})
    for a in session.scalars(select(m.Vendor1099Adjustment).where(m.Vendor1099Adjustment.company_id == cid,
                                                                  m.Vendor1099Adjustment.tax_year == year)):
        paid[a.vendor_id]["adjustments"] += _d(a.amount)
        paid[a.vendor_id]["detail"].append({"date": "", "ref": "Startup / adjustment: " + (a.note or ""), "amount": _f(a.amount)})
    thr = threshold_for(year)
    rows = []
    for vid, p in paid.items():
        v = vendors.get(vid)
        if v is None:
            continue
        total = p["checks"] + p["other"] + p["adjustments"]
        warn = []
        if v.is_1099 and not v.tin:
            warn.append("Missing Federal Id#")
        if v.is_1099 and not (v.address1 and v.city and v.state and v.zip):
            warn.append("Missing address")
        rows.append({"vendor_id": v.id, "name": v.name, "legal_name": v.legal_name, "tin": v.tin if reveal else mask_tin(v.tin),
                     "tin_type": v.tin_type, "address": address_of(v), "is_1099": v.is_1099, "box": v.box_1099,
                     "checks": _f(p["checks"]), "other_payments": _f(p["other"]), "adjustments": _f(p["adjustments"]),
                     "total": _f(total), "meets_threshold": total >= thr, "reportable": v.is_1099 and total >= thr,
                     "warnings": warn, "detail": sorted(p["detail"], key=lambda x: x["date"])})
    rows.sort(key=lambda r: (not r["reportable"], r["name"].lower()))
    rep = [r for r in rows if r["reportable"]]
    return {"tax_year": year, "threshold": _f(thr), "rows": rows, "reportable_count": len(rep),
            "reportable_total": float(sum(_d(r["total"]) for r in rep)),
            "note": "Data and printout only - no e-filing. Credit card payments are excluded (the card company reports them "
                    "on 1099-K). Payments made in QuickBooks before switching belong in startup / adjustment amounts."}


def csv_1099(session: Session, cid: int, year: int) -> str:
    rep = report_1099(session, cid, year, reveal=True)
    vendors = {v.id: v for v in session.scalars(select(m.Vendor).where(m.Vendor.company_id == cid))}
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(["tax_year", "form", "box", "recipient_name", "recipient_legal_name", "tin_type", "tin", "address1", "address2",
                "city", "state", "zip", "amount", "missing"])
    for r in rep["rows"]:
        if not r["reportable"]:
            continue
        v = vendors[r["vendor_id"]]
        form = "1099-NEC" if r["box"] == "NEC1" else "1099-MISC"
        w.writerow([year, form, r["box"], v.name, v.legal_name, v.tin_type, v.tin, v.address1, v.address2, v.city, v.state, v.zip,
                    f"{r['total']:.2f}", "; ".join(r["warnings"])])
    return out.getvalue()


def pdf_1099(session: Session, cid: int, year: int) -> bytes:
    """Printout: summary list + one recipient statement page per reportable vendor (not the official red IRS form)."""
    from reportlab.lib.pagesizes import letter
    from reportlab.lib.units import inch
    from reportlab.pdfgen import canvas
    rep = report_1099(session, cid, year)
    comp = session.get(m.Company, cid)
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=letter)
    W, H = letter
    c.setFont("Helvetica-Bold", 14)
    c.drawString(0.6 * inch, H - 0.8 * inch, f"{comp.name if comp else ''} - 1099 Vendor Report {year}")
    c.setFont("Helvetica", 9)
    c.drawString(0.6 * inch, H - 1.05 * inch, f"Reporting threshold {rep['threshold']:,.0f}. {rep['reportable_count']} reportable "
                 f"vendors, total {rep['reportable_total']:,.2f}. Data only - no e-filing.")
    y = H - 1.45 * inch
    c.setFont("Helvetica-Bold", 8.5)
    for x, h in ((0.6, "Vendor"), (3.3, "Federal Id#"), (4.4, "Box"), (5.0, "Paid"), (6.0, "Reportable"), (6.9, "Warnings")):
        c.drawString(x * inch, y, h)
    c.setFont("Helvetica", 8.5)
    for r in rep["rows"]:
        y -= 0.2 * inch
        if y < 0.8 * inch:
            c.showPage()
            y = H - 0.8 * inch
            c.setFont("Helvetica", 8.5)
        c.drawString(0.6 * inch, y, r["name"][:44])
        c.drawString(3.3 * inch, y, r["tin"] or "-")
        c.drawString(4.4 * inch, y, r["box"] if r["is_1099"] else "-")
        c.drawRightString(5.8 * inch, y, f"{r['total']:,.2f}")
        c.drawString(6.0 * inch, y, "Yes" if r["reportable"] else "No")
        c.drawString(6.9 * inch, y, ", ".join(r["warnings"])[:30])
    c.showPage()
    for r in rep["rows"]:
        if not r["reportable"]:
            continue
        c.setFont("Helvetica-Bold", 13)
        c.drawString(0.8 * inch, H - 0.9 * inch, f"Form {'1099-NEC' if r['box'] == 'NEC1' else '1099-MISC'} data - tax year {year}")
        c.setFont("Helvetica", 10)
        yy = H - 1.4 * inch
        for label, val in (("Payer", comp.name if comp else ""), ("Recipient", r["legal_name"] or r["name"]),
                           ("Doing business as", r["name"] if r["legal_name"] else ""), ("Recipient TIN", r["tin"] or "MISSING"),
                           ("Address", r["address"].replace("\n", ", ") or "MISSING"),
                           ("Box " + ("1 Nonemployee compensation" if r["box"] == "NEC1" else r["box"]), DOLLAR + f"{r['total']:,.2f}")):
            c.drawString(0.8 * inch, yy, f"{label}:")
            c.drawString(2.6 * inch, yy, str(val)[:70])
            yy -= 0.25 * inch
        c.setFont("Helvetica-Bold", 9)
        yy -= 0.15 * inch
        c.drawString(0.8 * inch, yy, "Payments")
        c.setFont("Helvetica", 8.5)
        for dd in r["detail"][:40]:
            yy -= 0.18 * inch
            c.drawString(0.8 * inch, yy, dd["date"])
            c.drawString(1.8 * inch, yy, dd["ref"][:60])
            c.drawRightString(7.2 * inch, yy, f"{dd['amount']:,.2f}")
        c.showPage()
    c.save()
    return buf.getvalue()


# ============================================================================= bank reconciliation (1-5)
def _last_final(session: Session, cid: int, account: int) -> Optional[dict]:
    r = session.scalar(select(m.BankReconciliation).where(m.BankReconciliation.company_id == cid,
                                                          m.BankReconciliation.cash_account == int(account),
                                                          m.BankReconciliation.status == "final")
                       .order_by(m.BankReconciliation.statement_date.desc(), m.BankReconciliation.id.desc()).limit(1))
    return {"id": r.id, "statement_date": r.statement_date.isoformat(), "statement_balance": _f(r.statement_balance)} if r else None


def _void_keys(session: Session, cid: int) -> set[tuple[str, int]]:
    keys = set()
    for (i,) in session.execute(select(m.Disbursement.id).where(m.Disbursement.company_id == cid, m.Disbursement.status == "void",
                                                                m.Disbursement.kind != "payroll")):
        keys |= {("disbursement", i), ("disbursement_void", i)}
    for (i,) in session.execute(select(m.Disbursement.paycheck_id).where(m.Disbursement.company_id == cid,
                                                                         m.Disbursement.status == "void",
                                                                         m.Disbursement.kind == "payroll")):
        if i:
            keys |= {("paycheck", i), ("paycheck_void", i)}
    return keys


def rec_lines(session: Session, cid: int, account: int, statement_date: date, rec_id: Optional[int] = None) -> list[dict]:
    """Uncleared cash transactions through the statement date (+ the ones cleared on this reconciliation)."""
    from . import gl
    accts = gl._accounts(session, cid)
    a = accts.get(int(account))
    if a is None or a.account_type != "cash":
        raise ValidationError(f"{account} is not a cash account")
    cleared_other, cleared_here = set(), set()
    for lid, rid in session.execute(select(m.BankCleared.journal_line_id, m.BankCleared.reconciliation_id)
                                    .where(m.BankCleared.company_id == cid)):
        (cleared_here if rec_id and rid == rec_id else cleared_other).add(lid)
    q = (select(m.JournalLine, m.JournalEntry).join(m.JournalEntry, m.JournalEntry.id == m.JournalLine.entry_id)
         .where(m.JournalLine.company_id == cid, m.JournalLine.account_id == a.id, m.JournalEntry.entry_date <= statement_date)
         .order_by(m.JournalEntry.entry_date, m.JournalEntry.entry_number, m.JournalLine.line_no))
    raw = [(ln, e) for ln, e in session.execute(q) if ln.id not in cleared_other]
    voids = _void_keys(session, cid)
    by_entry = {e.id: (ln, e) for ln, e in raw}
    skip = set()
    for ln, e in raw:                                       # reversal pairs and voided checks net to zero: hide both
        if ln.id in cleared_here:
            continue
        if e.reversed_by_entry_id and e.reversed_by_entry_id in by_entry and by_entry[e.reversed_by_entry_id][0].id not in cleared_here:
            skip |= {ln.id, by_entry[e.reversed_by_entry_id][0].id}
        if (e.source_type, e.source_id) in voids:
            skip.add(ln.id)
    disb = {d.id: d for d in session.scalars(select(m.Disbursement).where(m.Disbursement.company_id == cid))}
    by_pc = {d.paycheck_id: d for d in disb.values() if d.paycheck_id}
    out = []
    for ln, e in raw:
        if ln.id in skip:
            continue
        num = None
        if e.source_type in ("disbursement", "disbursement_void") and e.source_id in disb:
            num = disb[e.source_id].check_number
        elif e.source_type in ("paycheck", "paycheck_void") and e.source_id in by_pc:
            num = by_pc[e.source_id].check_number
        amt = _d(ln.debit) - _d(ln.credit)
        out.append({"line_id": ln.id, "entry_id": e.id, "entry_number": e.entry_number, "date": e.entry_date.isoformat(),
                    "source": e.source, "check_number": num, "description": e.description, "memo": ln.memo,
                    "deposit": _f(amt) if amt > 0 else 0.0, "payment": _f(-amt) if amt < 0 else 0.0, "amount": _f(amt),
                    "cleared": ln.id in cleared_here})
    return out


def get_rec(session: Session, cid: int, rid: int) -> m.BankReconciliation:
    r = session.get(m.BankReconciliation, int(rid))
    if r is None or r.company_id != cid:
        raise NotFoundError(f"Reconciliation {rid} not found")
    return r


def rec_state(session: Session, cid: int, account: int, statement_date: Optional[date] = None, rec_id: Optional[int] = None) -> dict:
    """The working reconciliation for an account: the open draft if there is one, else a new (unsaved) one."""
    r = get_rec(session, cid, rec_id) if rec_id else session.scalar(
        select(m.BankReconciliation).where(m.BankReconciliation.company_id == cid, m.BankReconciliation.cash_account == int(account),
                                           m.BankReconciliation.status == "draft").limit(1))
    last = _last_final(session, cid, account)
    if r is not None:
        sd, sb, beg = r.statement_date, _d(r.statement_balance), _d(r.beginning_balance)
        if r.status == "final" and last and last["id"] == r.id:
            last = _prev_final(session, cid, r)
    else:
        sd = statement_date or local_today()
        beg = _d(last["statement_balance"]) if last else ZERO
        sb = ZERO
    lines = rec_lines(session, cid, account, sd, r.id if r else None)
    return _summary(session, cid, account, r, sd, sb, beg, lines, last)


def _prev_final(session: Session, cid: int, r: m.BankReconciliation) -> Optional[dict]:
    p = session.scalar(select(m.BankReconciliation).where(m.BankReconciliation.company_id == cid,
                                                          m.BankReconciliation.cash_account == r.cash_account,
                                                          m.BankReconciliation.status == "final", m.BankReconciliation.id != r.id,
                                                          m.BankReconciliation.statement_date <= r.statement_date)
                       .order_by(m.BankReconciliation.statement_date.desc(), m.BankReconciliation.id.desc()).limit(1))
    return {"id": p.id, "statement_date": p.statement_date.isoformat(), "statement_balance": _f(p.statement_balance)} if p else None


def _summary(session, cid, account, r, sd, sb, beg, lines, last) -> dict:
    from . import gl
    cleared = [x for x in lines if x["cleared"]]
    cl_dep = sum((_d(x["deposit"]) for x in cleared), ZERO)
    cl_pay = sum((_d(x["payment"]) for x in cleared), ZERO)
    cleared_bal = beg + cl_dep - cl_pay
    out_chk = sum((_d(x["payment"]) for x in lines if not x["cleared"]), ZERO)
    out_dep = sum((_d(x["deposit"]) for x in lines if not x["cleared"]), ZERO)
    a = gl._accounts(session, cid)[int(account)]
    book = gl._balances(session, cid, None, sd).get(a.id, ZERO)
    return {"id": r.id if r else None, "status": r.status if r else "new", "cash_account": int(account), "account_name": a.short_name,
            "statement_date": sd.isoformat(), "statement_balance": _f(sb), "beginning_balance": _f(beg),
            "beginning_locked": last is not None, "last_reconciled": last,
            "cleared_deposits": _f(cl_dep), "cleared_payments": _f(cl_pay), "cleared_count": len(cleared),
            "cleared_balance": _f(cleared_bal), "difference": _f(sb - cleared_bal),
            "outstanding_checks": _f(out_chk), "deposits_in_transit": _f(out_dep), "book_balance": _f(book),
            "adjusted_bank_balance": _f(sb - out_chk + out_dep), "lines": lines,
            "notes": r.notes if r else ""}


def save_rec(session: Session, cid: int, data: dict, actor: str, channel: str = "api") -> dict:
    account = int(data.get("cash_account") or 0)
    sd = _date(data.get("statement_date"), "statement_date")
    r = get_rec(session, cid, data["id"]) if data.get("id") else session.scalar(
        select(m.BankReconciliation).where(m.BankReconciliation.company_id == cid, m.BankReconciliation.cash_account == account,
                                           m.BankReconciliation.status == "draft").limit(1))
    if r is not None:
        account = r.cash_account
    rec_lines(session, cid, account, sd)                    # validates the cash account
    last = _last_final(session, cid, account)
    if last and (r is None or last["id"] != r.id) and sd < date.fromisoformat(last["statement_date"]):
        raise ValidationError(f"The statement date must be after the last reconciled statement ({last['statement_date']})")
    if r is None:
        r = m.BankReconciliation(company_id=cid, cash_account=account, statement_date=sd, status="draft", created_by=actor,
                                 beginning_balance=_d(last["statement_balance"]) if last else _d(data.get("beginning_balance")))
        session.add(r)
        session.flush()
    if r.status != "draft":
        raise ValidationError("This reconciliation is finished - reopen it first")
    r.statement_date = sd
    r.statement_balance = _d(data.get("statement_balance"))
    if not last and data.get("beginning_balance") not in (None, ""):
        r.beginning_balance = _d(data.get("beginning_balance"))
    r.notes = str(data.get("notes") or r.notes or "")[:2000]
    if data.get("cleared_line_ids") is not None:
        want = {int(x) for x in data["cleared_line_ids"]}
        allowed = {x["line_id"] for x in rec_lines(session, cid, account, sd, r.id)}
        bad = want - allowed
        if bad:
            raise ValidationError(f"Lines {sorted(bad)[:5]} can't be cleared on this statement (dated after the cutoff or "
                                  "already cleared)")
        for bc in session.scalars(select(m.BankCleared).where(m.BankCleared.reconciliation_id == r.id)):
            if bc.journal_line_id not in want:
                session.delete(bc)
        session.flush()
        have = set(session.scalars(select(m.BankCleared.journal_line_id).where(m.BankCleared.reconciliation_id == r.id)))
        for lid in want - have:
            session.add(m.BankCleared(company_id=cid, reconciliation_id=r.id, journal_line_id=lid))
    session.flush()
    if data.get("finalize"):
        return finalize_rec(session, cid, r.id, actor, channel)
    st = rec_state(session, cid, account, rec_id=r.id)
    audit(session, cid, "bankrec.save", "bank_reconciliation", r.id, actor, channel,
          {"account": account, "statement_date": sd.isoformat(), "cleared": st["cleared_count"]})
    return st


def finalize_rec(session: Session, cid: int, rid: int, actor: str, channel: str = "api") -> dict:
    r = get_rec(session, cid, rid)
    st = rec_state(session, cid, r.cash_account, rec_id=r.id)
    if abs(_d(st["difference"])) > 0:
        raise ValidationError(f"Out of balance by {st['difference']:,.2f} - clear the matching transactions or check the "
                              "statement balance")
    r.status, r.finalized_by, r.finalized_at = "final", actor, datetime.now(timezone.utc)
    session.flush()
    audit(session, cid, "bankrec.finalize", "bank_reconciliation", r.id, actor, channel,
          {"account": r.cash_account, "statement_date": r.statement_date.isoformat(), "statement_balance": str(r.statement_balance)})
    return rec_state(session, cid, r.cash_account, rec_id=r.id)


def reopen_rec(session: Session, cid: int, rid: int, actor: str, channel: str = "api") -> dict:
    r = get_rec(session, cid, rid)
    last = _last_final(session, cid, r.cash_account)
    if r.status != "final" or not last or last["id"] != r.id:
        raise ValidationError("Only the most recent finished reconciliation can be reopened")
    if session.scalar(select(m.BankReconciliation.id).where(m.BankReconciliation.company_id == cid,
                                                            m.BankReconciliation.cash_account == r.cash_account,
                                                            m.BankReconciliation.status == "draft").limit(1)):
        raise ValidationError("Delete or finish the draft reconciliation for this account first")
    r.status, r.finalized_by, r.finalized_at = "draft", None, None
    session.flush()
    audit(session, cid, "bankrec.reopen", "bank_reconciliation", r.id, actor, channel, {"account": r.cash_account})
    return rec_state(session, cid, r.cash_account, rec_id=r.id)


def delete_draft(session: Session, cid: int, rid: int, actor: str, channel: str = "api") -> dict:
    r = get_rec(session, cid, rid)
    if r.status != "draft":
        raise ValidationError("Only a draft reconciliation can be deleted")
    session.delete(r)
    session.flush()
    audit(session, cid, "bankrec.delete", "bank_reconciliation", rid, actor, channel, {})
    return {"deleted": rid}


def rec_history(session: Session, cid: int, account: Optional[int] = None) -> list[dict]:
    q = select(m.BankReconciliation).where(m.BankReconciliation.company_id == cid)
    if account:
        q = q.where(m.BankReconciliation.cash_account == int(account))
    return [{"id": r.id, "cash_account": r.cash_account, "statement_date": r.statement_date.isoformat(),
             "statement_balance": _f(r.statement_balance), "beginning_balance": _f(r.beginning_balance), "status": r.status,
             "finalized_by": r.finalized_by, "finalized_at": r.finalized_at.isoformat() if r.finalized_at else None}
            for r in session.scalars(q.order_by(m.BankReconciliation.statement_date.desc(), m.BankReconciliation.id.desc()))]


def rec_report_pdf(session: Session, cid: int, rid: int) -> bytes:
    from reportlab.lib.pagesizes import letter
    from reportlab.lib.units import inch
    from reportlab.pdfgen import canvas
    r = get_rec(session, cid, rid)
    st = rec_state(session, cid, r.cash_account, rec_id=r.id)
    comp = session.get(m.Company, cid)
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=letter)
    W, H = letter
    c.setFont("Helvetica-Bold", 14)
    c.drawString(0.6 * inch, H - 0.8 * inch, f"{comp.name if comp else ''} - Bank Reconciliation")
    c.setFont("Helvetica", 10)
    c.drawString(0.6 * inch, H - 1.05 * inch, f"Account {st['cash_account']} {st['account_name']} - statement {st['statement_date']} "
                 f"({'finished' if st['status'] == 'final' else 'DRAFT'})")
    y = H - 1.5 * inch
    for label, val in (("Beginning balance", st["beginning_balance"]), ("Cleared deposits", st["cleared_deposits"]),
                       ("Cleared checks / payments", -st["cleared_payments"]), ("Cleared balance", st["cleared_balance"]),
                       ("Statement balance", st["statement_balance"]), ("Difference", st["difference"]), ("", None),
                       ("Statement balance", st["statement_balance"]), ("Less outstanding checks", -st["outstanding_checks"]),
                       ("Plus deposits in transit", st["deposits_in_transit"]), ("Adjusted bank balance", st["adjusted_bank_balance"]),
                       ("General ledger balance", st["book_balance"])):
        if val is None:
            y -= 0.12 * inch
            continue
        c.drawString(0.8 * inch, y, label)
        c.drawRightString(4.6 * inch, y, f"{val:,.2f}")
        y -= 0.22 * inch
    for title, rows in (("Cleared on this statement", [x for x in st["lines"] if x["cleared"]]),
                        ("Outstanding (not cleared)", [x for x in st["lines"] if not x["cleared"]])):
        y -= 0.2 * inch
        c.setFont("Helvetica-Bold", 10)
        c.drawString(0.6 * inch, y, f"{title} ({len(rows)})")
        c.setFont("Helvetica", 8.5)
        for x in rows:
            y -= 0.18 * inch
            if y < 0.7 * inch:
                c.showPage()
                y = H - 0.8 * inch
                c.setFont("Helvetica", 8.5)
            c.drawString(0.6 * inch, y, x["date"])
            c.drawString(1.5 * inch, y, str(x["check_number"] or ""))
            c.drawString(2.1 * inch, y, (x["description"] or "")[:62])
            c.drawRightString(7.9 * inch, y, f"{x['amount']:,.2f}")
    c.save()
    return buf.getvalue()
