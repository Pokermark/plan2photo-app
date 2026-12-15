"""v8.27.0: bank statement import for 1-5 Bank Reconciliation (CSV from any bank's website, or OFX / QFX / QBO downloads).

The import reads the statement, then matches each bank line to an uncleared book line (journal line on the cash account) through
the statement date. It NEVER saves anything: the office sees the matches, ticks them on the reconciliation screen, and still
presses Save / Finish as before. Bank lines with no book match (bank fees, interest, a deposit not entered yet) are listed so the
bookkeeper can enter them.

Matching, strongest first (each book line and each bank line is used at most once):
  1. check number on the bank line = check number on the book line, and the amounts agree to the penny
  2. same amount and direction, bank date within 0-60 days after the book date (checks clear late) or 5 days before
     - the closest date wins; two book lines with the same amount and an equally close date are flagged "check it"
"""
from __future__ import annotations

import csv
import io
import re
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any, Optional

from sqlalchemy.orm import Session

from .operations import ValidationError

MAX_BYTES = 2_000_000
MAX_ROWS = 5000
CENT = Decimal("0.01")

_DATE_COLS = ("posting date", "posted date", "post date", "transaction date", "trans date", "date posted", "date", "effective date")
_DESC_COLS = ("description", "payee", "name", "memo", "details", "transaction description", "narrative", "merchant", "transaction")
_AMT_COLS = ("amount", "transaction amount", "amt", "net amount")
_DEBIT_COLS = ("debit", "debits", "withdrawal", "withdrawals", "withdrawal amount", "debit amount", "payments", "payment", "money out")
_CREDIT_COLS = ("credit", "credits", "deposit", "deposits", "deposit amount", "credit amount", "money in")
_CHECK_COLS = ("check number", "check #", "check no", "check no.", "check", "chk #", "chk", "check or slip #", "ref #", "reference", "serial number")
_BAL_COLS = ("balance", "running balance", "ledger balance", "available balance")
_TYPE_COLS = ("type", "transaction type", "details", "debit/credit", "cr/dr")


def _money(s: Any) -> Optional[Decimal]:
    if s is None:
        return None
    t = str(s).strip()
    if not t:
        return None
    neg = t.startswith("(") and t.endswith(")") or t.endswith("-") or t.lower().endswith(" dr")
    t = re.sub(r"(?i)\s*(cr|dr)$", "", t)
    t = t.strip("()").rstrip("-").replace("$", "").replace(",", "").replace(" ", "")
    if t.startswith("+"):
        t = t[1:]
    try:
        v = Decimal(t)
    except InvalidOperation:
        return None
    return (-abs(v) if neg else v).quantize(CENT)


def _date(s: Any) -> Optional[date]:
    t = str(s or "").strip()
    if not t:
        return None
    t = t.split("T")[0].split(" ")[0]
    for fmt in ("%m/%d/%Y", "%m/%d/%y", "%Y-%m-%d", "%m-%d-%Y", "%m-%d-%y", "%Y/%m/%d", "%d-%b-%Y", "%d-%b-%y", "%b %d %Y", "%Y%m%d"):
        try:
            return datetime.strptime(t, fmt).date()
        except ValueError:
            continue
    return None


def _find(header: list[str], names: tuple[str, ...]) -> Optional[int]:
    h = [re.sub(r"\s+", " ", x.strip().lower().replace("\ufeff", "")) for x in header]
    for n in names:                                   # exact names first, in priority order
        if n in h:
            return h.index(n)
    for n in names:
        for i, x in enumerate(h):
            if x.startswith(n):
                return i
    return None


def _check_from_text(desc: str) -> Optional[str]:
    m = re.search(r"(?i)\b(?:check|chk|ck)\s*(?:#|no\.?|number)?\s*(\d{3,8})\b", desc or "")
    if not m:
        return None
    return m.group(1).lstrip("0") or None


def parse_csv(text: str) -> dict:
    sample = text[:4096]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel
    rows = [r for r in csv.reader(io.StringIO(text), dialect) if any(c.strip() for c in r)]
    # the header is the first row that names a date column and an amount (or debit / credit) column; banks often put
    # account info lines above it
    hi = None
    for i, r in enumerate(rows[:25]):
        if _find(r, _DATE_COLS) is not None and (_find(r, _AMT_COLS) is not None or _find(r, _DEBIT_COLS) is not None
                                                  or _find(r, _CREDIT_COLS) is not None):
            hi = i
            break
    if hi is None:
        raise ValidationError("Couldn't find the column headings in this file. It needs a Date column and an Amount column "
                              "(or Debit and Credit columns). Download the statement as CSV from your bank's website and try again.")
    head = rows[hi]
    ci = {"date": _find(head, _DATE_COLS), "desc": _find(head, _DESC_COLS), "amount": _find(head, _AMT_COLS),
          "debit": _find(head, _DEBIT_COLS), "credit": _find(head, _CREDIT_COLS), "check": _find(head, _CHECK_COLS),
          "balance": _find(head, _BAL_COLS), "type": _find(head, _TYPE_COLS)}
    if ci["check"] is not None and ci["check"] in (ci["amount"], ci["desc"], ci["date"]):
        ci["check"] = None
    if ci["type"] is not None and ci["type"] in (ci["desc"], ci["amount"]):
        ci["type"] = None
    out, skipped, last_bal = [], 0, None
    for r in rows[hi + 1:]:
        g = lambda k: r[ci[k]].strip() if ci[k] is not None and ci[k] < len(r) else ""
        d = _date(g("date"))
        if d is None:
            skipped += 1
            continue
        amt = None
        if ci["amount"] is not None:
            amt = _money(g("amount"))
            typ = g("type").lower()
            if amt is not None and amt > 0 and typ in ("debit", "dr", "withdrawal", "check", "dbit"):
                amt = -amt
        if amt is None and (ci["debit"] is not None or ci["credit"] is not None):
            de, cr = _money(g("debit")), _money(g("credit"))
            if de:
                amt = -abs(de)
            elif cr:
                amt = abs(cr)
        if amt is None or amt == 0:
            skipped += 1
            continue
        desc = g("desc")
        chk = re.sub(r"\D", "", g("check")).lstrip("0") or _check_from_text(desc)
        bal = _money(g("balance"))
        out.append({"date": d, "description": desc[:200], "amount": amt, "check_number": chk or None, "balance": bal})
        if bal is not None:
            last_bal = (d, bal)
        if len(out) >= MAX_ROWS:
            break
    ending = None
    if last_bal is not None and out:
        # banks list newest first or oldest first; the ending balance is the one on the latest date
        dated = [x for x in out if x["balance"] is not None]
        newest = max(dated, key=lambda x: x["date"])
        same_day = [x for x in dated if x["date"] == newest["date"]]
        first_is_newest = out[0]["date"] >= out[-1]["date"] and out[0]["date"] != out[-1]["date"]
        ending = (same_day[0] if first_is_newest else same_day[-1])["balance"]
    return {"format": "csv", "rows": out, "skipped": skipped, "ending_balance": ending}


def _ofx_tag(block: str, tag: str) -> str:
    m = re.search(r"<" + tag + r">\s*([^<\r\n]*)", block, re.I)
    return m.group(1).strip() if m else ""


def parse_ofx(text: str) -> dict:
    out = []
    for blk in re.findall(r"(?is)<STMTTRN>(.*?)(?:</STMTTRN>|(?=<STMTTRN>)|(?=</BANKTRANLIST>))", text):
        d = _date(_ofx_tag(blk, "DTPOSTED")[:8])
        amt = _money(_ofx_tag(blk, "TRNAMT"))
        if d is None or amt is None or amt == 0:
            continue
        name, memo = _ofx_tag(blk, "NAME"), _ofx_tag(blk, "MEMO")
        chk = re.sub(r"\D", "", _ofx_tag(blk, "CHECKNUM")).lstrip("0") or _check_from_text(name + " " + memo)
        desc = name if not memo or memo == name else (name + " - " + memo if name else memo)
        out.append({"date": d, "description": desc[:200], "amount": amt, "check_number": chk or None, "balance": None})
        if len(out) >= MAX_ROWS:
            break
    if not out:
        raise ValidationError("No transactions found in this OFX / QFX file")
    lb = re.search(r"(?is)<LEDGERBAL>(.*?)(?:</LEDGERBAL>|<AVAILBAL>|$)", text)
    ending = _money(_ofx_tag(lb.group(1), "BALAMT")) if lb else None
    return {"format": "ofx", "rows": out, "skipped": 0, "ending_balance": ending}


def parse_statement(text: str, filename: str = "") -> dict:
    if not text or not text.strip():
        raise ValidationError("The file is empty")
    if len(text.encode("utf-8", "ignore")) > MAX_BYTES:
        raise ValidationError("The file is too large (2 MB max). Download a shorter date range from your bank.")
    t = text.lstrip("\ufeff")
    if re.search(r"(?i)<OFX>|OFXHEADER|<STMTTRN>", t[:20000]) or filename.lower().endswith((".ofx", ".qfx", ".qbo")):
        return parse_ofx(t)
    return parse_csv(t)


def _book_check(x: dict) -> Optional[str]:
    n = x.get("check_number")
    return str(n).lstrip("0") if n not in (None, "", 0) else None


def match_statement(session: Session, cid: int, account: int, statement_date: date, text: str, filename: str = "",
                    rec_id: Optional[int] = None) -> dict:
    """Read a bank statement and match it to the uncleared book lines. Read only - nothing is saved."""
    from . import payables as pay
    st = parse_statement(text, filename)
    rows = sorted(st["rows"], key=lambda x: x["date"])
    cutoff = statement_date
    bank_in = [dict(r, idx=i) for i, r in enumerate(rows) if r["date"] <= cutoff]
    later = len(rows) - len(bank_in)
    book = pay.rec_lines(session, cid, account, statement_date, rec_id)
    for b in book:
        b["_amt"] = Decimal(str(b["amount"])).quantize(CENT)
        b["_date"] = date.fromisoformat(b["date"])
    used_book: set[int] = set()
    matches: dict[int, dict] = {}
    # pass 1: check numbers
    by_check: dict[str, list[dict]] = {}
    for b in book:
        c = _book_check(b)
        if c and b["_amt"] < 0:
            by_check.setdefault(c, []).append(b)
    for r in bank_in:
        c = r["check_number"]
        if not c or r["amount"] >= 0:
            continue
        cands = [b for b in by_check.get(c, []) if b["line_id"] not in used_book]
        if not cands:
            continue
        b = cands[0]
        if b["_amt"] == r["amount"]:
            matches[r["idx"]] = {"line_id": b["line_id"], "how": "check", "sure": True}
        else:
            matches[r["idx"]] = {"line_id": b["line_id"], "how": "check_amount_differs", "sure": False,
                                 "book_amount": float(b["_amt"])}
        used_book.add(b["line_id"])
    # pass 2: amount + date window, closest date wins (bank rows in date order)
    for r in bank_in:
        if r["idx"] in matches:
            continue
        cands = []
        for b in book:
            if b["line_id"] in used_book or b["_amt"] != r["amount"]:
                continue
            lag = (r["date"] - b["_date"]).days
            if -5 <= lag <= 60:
                # a book check with a number that the bank line says is a different check is not this one
                if r["check_number"] and _book_check(b) and _book_check(b) != r["check_number"]:
                    continue
                cands.append((abs(lag), b))
        if not cands:
            continue
        cands.sort(key=lambda x: (x[0], x[1]["_date"], x[1]["line_id"]))
        best = cands[0]
        tie = len(cands) > 1 and cands[1][0] == best[0]
        matches[r["idx"]] = {"line_id": best[1]["line_id"], "how": "amount_date", "sure": not tie and best[0] <= 10,
                             "days_apart": best[0]}
        used_book.add(best[1]["line_id"])
    by_line = {b["line_id"]: b for b in book}
    out_rows = []
    for r in bank_in:
        mt = matches.get(r["idx"])
        b = by_line.get(mt["line_id"]) if mt else None
        out_rows.append({"date": r["date"].isoformat(), "description": r["description"], "amount": float(r["amount"]),
                         "check_number": r["check_number"], "match": None if not mt else {
                             "line_id": mt["line_id"], "how": mt["how"], "sure": mt["sure"], "days_apart": mt.get("days_apart"),
                             "book_amount": mt.get("book_amount"), "book_date": b["date"] if b else None,
                             "book_description": (b.get("description") or b.get("memo") or "") if b else "",
                             "book_check_number": b.get("check_number") if b else None, "entry_number": b.get("entry_number") if b else None}})
    unmatched_bank = [x for x in out_rows if not x["match"]]
    book_left = [{"line_id": b["line_id"], "date": b["date"], "description": b.get("description") or b.get("memo") or "",
                  "check_number": b.get("check_number"), "amount": b["amount"]} for b in book if b["line_id"] not in used_book]
    dep = sum((r["amount"] for r in bank_in if r["amount"] > 0), Decimal("0"))
    pay_ = sum((-r["amount"] for r in bank_in if r["amount"] < 0), Decimal("0"))
    sure_ids = [x["match"]["line_id"] for x in out_rows if x["match"] and x["match"]["sure"]]
    check_ids = [x["match"]["line_id"] for x in out_rows if x["match"] and not x["match"]["sure"]]
    return {"format": st["format"], "cash_account": int(account), "statement_date": statement_date.isoformat(),
            "bank_lines": len(bank_in), "skipped_rows": st["skipped"], "after_statement_date": later,
            "bank_deposits": float(dep), "bank_payments": float(pay_), "ending_balance":
                float(st["ending_balance"]) if st["ending_balance"] is not None else None,
            "matched": len(sure_ids) + len(check_ids), "matched_sure": len(sure_ids), "matched_check": len(check_ids),
            "sure_line_ids": sure_ids, "check_line_ids": check_ids, "rows": out_rows,
            "unmatched_bank": len(unmatched_bank), "unmatched_book": book_left,
            "note": "Nothing is saved yet. Tick the matches on the reconciliation, then Save or Finish as usual. "
                    "Bank lines with no match (bank fees, interest, deposits not entered yet) need a journal entry or a "
                    "deposit in the books first."}



# ============================================================================= v8.28.0: one-tap bank fee / interest entry
FEE_DEFAULT, INTEREST_DEFAULT = 8900, 9100                 # Bank Charges, Interest Income (default chart of accounts)
_ITEM_TYPES = ("admin_expense", "overhead_expense", "other_expense", "other_income", "equipment_expense", "operating_income")


def item_accounts(session: Session, cid: int) -> dict:
    """GL accounts a bank-only line can go to (expenses / other income; never cash, AR, AP or dedicated accounts)."""
    from . import gl
    accts = [a for a in gl._accounts(session, cid).values() if a.active and not a.dedicated and a.account_type in _ITEM_TYPES]
    accts.sort(key=lambda a: a.number)
    nums = {a.number for a in accts}

    def pick(default: int, words: tuple[str, ...]) -> Optional[int]:
        if default in nums:
            return default
        for a in accts:
            if any(w in (a.short_name or "").lower() for w in words):
                return a.number
        return None
    return {"accounts": [{"number": a.number, "name": a.short_name, "type": a.account_type} for a in accts],
            "fee_default": pick(FEE_DEFAULT, ("bank", "service charge")), "interest_default": pick(INTEREST_DEFAULT, ("interest income",))}


def record_bank_item(session: Session, cid: int, data: dict, actor: str, channel: str = "api") -> dict:
    """Post a journal entry for a bank line that is not in the books (fee, interest, a deposit not entered yet...).
    amount < 0 = money out of the bank (debit the GL account, credit cash); amount > 0 = money in (debit cash, credit GL).
    Returns the entry and the cash line id so the reconciliation can tick it cleared."""
    from sqlalchemy import select
    from .. import models as m
    from . import gl
    cash = int(data.get("cash_account") or 0)
    accts = gl._accounts(session, cid)
    ca = accts.get(cash)
    if ca is None or ca.account_type != "cash":
        raise ValidationError("Pick the cash (bank) account first")
    amt = _money(data.get("amount"))
    if amt is None or amt == 0:
        raise ValidationError("The bank line has no amount")
    d = _date(data.get("entry_date") or data.get("date"))
    if d is None:
        raise ValidationError("The bank line needs a date (YYYY-MM-DD)")
    choices = item_accounts(session, cid)
    acct = data.get("gl_account") or (choices["fee_default"] if amt < 0 else choices["interest_default"])
    if not acct:
        raise ValidationError("Pick the GL account for this line")
    acct = int(acct)
    if acct not in {a["number"] for a in choices["accounts"]}:
        raise ValidationError(f"Account {acct} can't take a bank fee / interest entry - pick an expense or other-income account")
    desc = " ".join(str(data.get("description") or ("Bank service charge" if amt < 0 else "Interest earned")).split())[:200]
    a = abs(amt)
    lines = ([{"account": acct, "debit": str(a), "memo": desc}, {"account": cash, "credit": str(a), "memo": desc}] if amt < 0 else
             [{"account": cash, "debit": str(a), "memo": desc}, {"account": acct, "credit": str(a), "memo": desc}])
    entry = gl.create_journal_entry(session, cid, {"entry_date": d.isoformat(), "description": desc,
                                                   "reference": "Bank statement", "lines": lines}, actor, channel)
    session.flush()
    line_id = session.scalar(select(m.JournalLine.id).where(m.JournalLine.entry_id == entry["id"],
                                                            m.JournalLine.account_id == ca.id).limit(1))
    from .operations import audit
    audit(session, cid, "bankrec.bank_item", "journal_entry", entry["id"], actor, channel,
          {"cash_account": cash, "gl_account": acct, "amount": str(amt), "date": d.isoformat(), "description": desc})
    return {"entry": entry, "entry_id": entry["id"], "entry_number": entry.get("entry_number"), "cash_line_id": line_id,
            "gl_account": acct, "amount": float(amt), "date": d.isoformat(), "description": desc}
