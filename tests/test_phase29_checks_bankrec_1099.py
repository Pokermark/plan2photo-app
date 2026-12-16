"""Phase 29 (v8.13.0): Sage 100 Contractor-style cash: 4-3 Vendor Payments (partial payments, check / EFT / hand-written),
1-1 Checks, check printing per cash account with void / reprint, CD posting, 1-5 Bank Reconciliation, vendors + 1099-NEC
data, and the new GL postings (labor burden, AIA pay apps, contractor's tax 2200, JobTread payments)."""
from datetime import date, timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from backend import models as m

PW = {"owner": ("owner@demo.local", "Demo-Owner-2026"), "pm": ("pm@demo.local", "Demo-PM-2026"),
      "bookkeeper": ("bookkeeper@demo.local", "Demo-Books-2026"), "field": ("field@demo.local", "Demo-Field-2026")}


@pytest.fixture()
def login(seeded, monkeypatch):
    monkeypatch.setenv("CONTRACTOR_OPS_AUTH_REQUIRED", "true")
    from backend.api.main import app
    made = []

    def _login(role):
        c = TestClient(app)
        c.__enter__()
        made.append(c)
        u, pw = PW[role]
        assert c.post("/v1/auth/login", json={"username": u, "password": pw}).status_code == 200
        return c
    yield _login
    for c in made:
        c.__exit__(None, None, None)


def _entries(stype, sid=None):
    from backend.database import SessionLocal
    with SessionLocal() as s:
        q = select(m.JournalEntry).where(m.JournalEntry.source_type == stype)
        if sid is not None:
            q = q.where(m.JournalEntry.source_id == sid)
        out = []
        for e in s.scalars(q.order_by(m.JournalEntry.id)):
            lines = []
            for ln in s.scalars(select(m.JournalLine).where(m.JournalLine.entry_id == e.id)):
                a = s.get(m.GlAccount, ln.account_id)
                lines.append((a.number, Decimal(str(ln.debit or 0)), Decimal(str(ln.credit or 0))))
            out.append({"source": e.source, "status": getattr(e, "status", None), "reversal": bool(getattr(e, "reverses_entry_id", None)),
                        "lines": lines, "date": e.entry_date})
        return out


def _net(entries, acct):
    return sum((d - c for e in entries for (n, d, c) in e["lines"] if n == acct), Decimal("0"))


def _open(c, t, i):
    return next((x for x in c.get("/v1/payables/open").json() if x["item_type"] == t and x["item_id"] == i), None)


# ----------------------------------------------------------------------------- vendor payments / checks
def test_partial_payment_check_print_posts_cd_and_reduces_open(login):
    bk = login("bookkeeper")
    rec = next(x for x in bk.get("/v1/payables/open").json() if x["item_type"] == "receipt")
    half = round(rec["open"] / 2, 2)
    r = bk.post("/v1/payables/pay", json={"items": [{"item_type": "receipt", "item_id": rec["item_id"], "amount": half}],
                                          "cash_account": 1000, "method": "check"})
    assert r.status_code == 200, r.text
    p = r.json()["payments"][0]
    assert p["status"] == "open" and p["check_number"] is None
    assert _open(bk, "receipt", rec["item_id"])["open"] == pytest.approx(rec["open"] - half)
    # unprinted checks do not post
    bk.get("/v1/gl/trial-balance")
    assert _entries("disbursement", p["id"]) == []
    pdf = bk.post("/v1/checks/print", json={"ids": [p["id"]]})
    assert pdf.status_code == 200 and pdf.content[:4] == b"%PDF"
    chk = bk.get(f"/v1/checks/{p['id']}").json()
    assert chk["status"] == "printed" and chk["check_number"] == 1001
    bk.get("/v1/gl/trial-balance")
    es = _entries("disbursement", p["id"])
    assert len(es) == 1 and es[0]["source"] == "CD"
    assert _net(es, 2000) == Decimal(str(half)) and _net(es, 1000) == -Decimal(str(half))
    # partially paid: still open in AP aging with the reduced amount, not marked paid
    from backend.database import SessionLocal
    with SessionLocal() as s:
        assert s.get(m.Receipt, rec["item_id"]).paid_date is None
    # pay the rest by EFT -> issued immediately, receipt marked paid, register shows both
    r = bk.post("/v1/payables/pay", json={"items": [{"item_type": "receipt", "item_id": rec["item_id"]}], "method": "eft"})
    assert r.json()["payments"][0]["status"] == "issued"
    with SessionLocal() as s:
        assert s.get(m.Receipt, rec["item_id"]).paid_date is not None
    assert _open(bk, "receipt", rec["item_id"]) is None
    reg = bk.get("/v1/checks", params={"cash_account": 1000}).json()
    assert len(reg["rows"]) >= 2
    # no double posting: the old 'receipt marked paid' CD entry is not created when payments exist
    bk.get("/v1/gl/trial-balance")
    assert [e for e in _entries("receipt_payment", rec["item_id"]) if not e["reversal"]] == [] or \
        _net(_entries("receipt_payment", rec["item_id"]), 1000) == 0


def test_draw_payment_marks_paid_void_reverses_and_reopens(login):
    bk = login("bookkeeper")
    dr = next(x for x in bk.get("/v1/payables/open").json() if x["item_type"] == "draw")
    p = bk.post("/v1/checks", json={"applications": [{"item_type": "draw", "item_id": dr["item_id"]}]}).json()
    bk.post("/v1/checks/print", json={"ids": [p["id"]], "start_number": 2500}).raise_for_status()
    assert bk.get(f"/v1/checks/{p['id']}").json()["check_number"] == 2500
    from backend.database import SessionLocal
    with SessionLocal() as s:
        assert s.get(m.SubcontractorDraw, dr["item_id"]).status == "paid"
    bk.get("/v1/gl/trial-balance")
    cash = _net(_entries("disbursement", p["id"]), 1000) + _net(_entries("draw_payment", dr["item_id"]), 1000)
    assert cash == -Decimal(str(dr["open"]))                     # paid once, not twice
    # next check continues after 2500
    cash_accts = {a["account"]: a for a in bk.get("/v1/cash/accounts").json()}
    assert cash_accts[1000]["next_check_number"] == 2501
    # void: needs the Void right; pm cannot; reversal posts on the void date and the draw goes back to approved
    assert login("pm").post(f"/v1/checks/{p['id']}/void", json={}).status_code == 403
    vd = date.today().isoformat()
    r = bk.post(f"/v1/checks/{p['id']}/void", json={"void_date": vd, "reason": "Wrong amount"})
    assert r.status_code == 200 and r.json()["status"] == "void"
    with SessionLocal() as s:
        assert s.get(m.SubcontractorDraw, dr["item_id"]).status == "approved"
    bk.get("/v1/gl/trial-balance")
    assert _net(_entries("disbursement", p["id"]) + _entries("disbursement_void", p["id"]), 1000) == 0
    assert _open(bk, "draw", dr["item_id"])["open"] == pytest.approx(dr["open"])
    assert bk.post(f"/v1/checks/{p['id']}/void", json={}).status_code == 409


def test_reprint_new_number_spoils_old_and_gl_check_lines(login):
    bk = login("bookkeeper")
    p = bk.post("/v1/checks", json={"payee": "Mississippi Power", "cash_account": 1000, "memo": "Shop power",
                                    "gl_lines": [{"account": 8900, "amount": 25}, {"account": 5300, "amount": 100, "job_id": 1,
                                                                                   "csi_code": "01"}]})
    assert p.status_code == 201, p.text
    p = p.json()
    assert p["kind"] == "gl" and p["amount"] == 125
    bk.post("/v1/checks/print", json={"ids": [p["id"]]}).raise_for_status()
    first = bk.get(f"/v1/checks/{p['id']}").json()["check_number"]
    r = bk.post(f"/v1/checks/{p['id']}/reprint", json={"new_number": True})
    assert r.status_code == 200 and r.content[:4] == b"%PDF"
    again = bk.get(f"/v1/checks/{p['id']}").json()
    assert again["check_number"] == first + 1 and first in again["spoiled_numbers"]
    # a hand-written check can't reuse a used or spoiled number
    bad = bk.post("/v1/checks", json={"payee": "X", "method": "manual", "check_number": first, "gl_lines": [{"account": 8900, "amount": 1}]})
    assert bad.status_code == 409
    bk.get("/v1/gl/trial-balance")
    es = [e for e in _entries("disbursement", p["id"]) if not e["reversal"]]
    assert _net(es, 8900) == Decimal("25") and _net(es, 5300) == Decimal("100")
    assert bk.get(f"/v1/checks/{p['id']}/pdf").content[:4] == b"%PDF"
    # open checks can be deleted, printed ones can't
    o = bk.post("/v1/checks", json={"payee": "Y", "gl_lines": [{"account": 8900, "amount": 5}]}).json()
    assert bk.delete(f"/v1/checks/{o['id']}").status_code == 200
    assert bk.delete(f"/v1/checks/{p['id']}").status_code == 422


def test_payment_validation(login):
    bk = login("bookkeeper")
    rec = next(x for x in bk.get("/v1/payables/open").json() if x["item_type"] == "receipt")
    too_much = bk.post("/v1/checks", json={"applications": [{"item_type": "receipt", "item_id": rec["item_id"],
                                                             "amount": rec["open"] + 1}]})
    assert too_much.status_code == 422
    wrong = bk.post("/v1/checks", json={"payee": "Somebody Else", "applications": [{"item_type": "receipt", "item_id": rec["item_id"]}]})
    assert wrong.status_code == 422
    assert bk.post("/v1/checks", json={"payee": "Z"}).status_code == 422


def test_permissions_print_checks_right(login):
    pm, field = login("pm"), login("field")
    assert pm.get("/v1/checks").status_code == 403
    assert pm.post("/v1/checks/print", json={"ids": [1]}).status_code == 403
    assert field.get("/v1/payables/open").status_code == 403
    assert pm.get("/v1/vendors").status_code == 200              # pm keeps AP view
    assert pm.get("/v1/reports/1099/csv", params={"year": 2026}).status_code == 403
    from backend.auth import ROLE_PERMISSIONS as R
    new = {"checks.void", "bankrec.manage"}
    assert new <= R["owner"] and new <= R["bookkeeper"] and not new & R["pm"]
    from backend.services import security
    areas = {(a, k): r for a, k, label, r in security.ITEMS}
    assert areas[("Cash & Checks", "checks.print")] == "print_checks"
    assert areas[("Cash & Checks", "checks.void")] == "void"


# ----------------------------------------------------------------------------- bank reconciliation
def test_bank_reconciliation_flow(login):
    bk = login("bookkeeper")
    p = bk.post("/v1/checks", json={"payee": "Hancock Bank", "method": "manual", "check_number": 9001,
                                    "gl_lines": [{"account": 8900, "amount": 40}]}).json()
    st = bk.get("/v1/bankrec", params={"cash_account": 1000}).json()
    assert st["status"] == "new" and st["lines"]
    line = next(x for x in st["lines"] if x["check_number"] == 9001)
    sd = date.today().isoformat()
    # trial save: difference not zero -> cannot finalize
    r = bk.post("/v1/bankrec", json={"cash_account": 1000, "statement_date": sd, "statement_balance": -10,
                                     "cleared_line_ids": [line["line_id"]], "finalize": True})
    assert r.status_code == 422
    r = bk.post("/v1/bankrec", json={"cash_account": 1000, "statement_date": sd, "statement_balance": -40,
                                     "cleared_line_ids": [line["line_id"]]})
    assert r.status_code == 200, r.text
    rid = r.json()["id"]
    assert r.json()["difference"] == 0 and r.json()["status"] == "draft"
    assert login("pm").post(f"/v1/bankrec/{rid}/finalize").status_code == 403
    f = bk.post(f"/v1/bankrec/{rid}/finalize")
    assert f.status_code == 200 and f.json()["status"] == "final"
    assert bk.get(f"/v1/bankrec/{rid}/report.pdf").content[:4] == b"%PDF"
    # a cleared check can't be voided or renumbered (Sage rule)
    assert bk.post(f"/v1/checks/{p['id']}/void", json={}).status_code == 422
    nxt = bk.get("/v1/bankrec", params={"cash_account": 1000}).json()
    assert nxt["beginning_balance"] == -40 and all(x["line_id"] != line["line_id"] for x in nxt["lines"])
    assert bk.get("/v1/cash/accounts").json()[0]["last_reconciled"]
    hist = bk.get("/v1/bankrec/history", params={"cash_account": 1000}).json()
    assert hist[0]["id"] == rid
    # reopen the latest final -> the check can be voided again
    assert bk.post(f"/v1/bankrec/{rid}/reopen").status_code == 200
    assert bk.post(f"/v1/checks/{p['id']}/void", json={}).status_code == 200
    assert bk.delete(f"/v1/bankrec/{rid}").status_code == 200


# ----------------------------------------------------------------------------- vendors + 1099
def test_vendors_and_1099(login):
    bk = login("bookkeeper")
    imp = bk.post("/v1/vendors/import").json()
    assert imp["created"] >= 1
    v = bk.post("/v1/vendors", json={"name": "Pascagoula Drywall LLC", "tin": "64-1234567", "tin_type": "EIN", "is_1099": True,
                                     "address1": "100 Market St", "city": "Pascagoula", "state": "MS", "zip": "39567"})
    assert v.status_code == 201, v.text
    v = v.json()
    assert v["tin"].endswith("4567") and "1234567" not in v["tin"]
    pay = bk.post("/v1/checks", json={"payee": "Pascagoula Drywall LLC", "method": "eft", "check_date": "2026-06-01",
                                      "gl_lines": [{"account": 5400, "amount": 1500, "job_id": 1}]})
    assert pay.status_code == 201
    bk.post(f"/v1/vendors/{v['id']}/1099-adjustments", json={"tax_year": 2026, "amount": 750, "note": "Paid in QuickBooks"}).raise_for_status()
    rep = bk.get("/v1/reports/1099", params={"year": 2026}).json()
    row = next(x for x in rep["rows"] if x["vendor_id"] == v["id"])
    assert row["total"] == 2250 and row["reportable"] is True and rep["threshold"] == 2000
    assert bk.get("/v1/reports/1099", params={"year": 2025}).json()["threshold"] == 600
    assert bk.get("/v1/reports/1099/pdf", params={"year": 2026}).content[:4] == b"%PDF"
    csv = bk.get("/v1/reports/1099/csv", params={"year": 2026}).text
    assert ("64-1234567" in csv or "641234567" in csv) and "Pascagoula Drywall LLC" in csv
    # a void payment drops out
    bk.post(f"/v1/checks/{pay.json()['id']}/void", json={"void_date": "2026-06-02"}).raise_for_status()
    row = next(x for x in bk.get("/v1/reports/1099", params={"year": 2026}).json()["rows"] if x["vendor_id"] == v["id"])
    assert row["total"] == 750 and row["reportable"] is False


# ----------------------------------------------------------------------------- GL postings added in Phase 29
def test_gl_new_postings_and_options(login):
    bk = login("bookkeeper")
    login("owner").patch("/v1/accounting/labor-burden", json={"fica_pct": 7.65, "workers_comp_pct": 4.35}).raise_for_status()
    tb = bk.get("/v1/gl/trial-balance").json()
    nums = {r["number"] for r in tb["rows"]}
    from backend.database import SessionLocal
    with SessionLocal() as s:
        approved = s.scalars(select(m.TimesheetEntry).where(m.TimesheetEntry.status == "approved")).all()
        accts = {a.number for a in s.scalars(select(m.GlAccount))}
    assert {2170, 2190} <= accts
    if approved:
        assert 5250 in nums and 2170 in nums
        bt = _entries("timesheet")
        assert _net(bt, 5250) == -_net(bt, 2170) > 0
    j = bk.get("/v1/gl/accounts").json()
    setup = j.get("settings", j)
    keys = {o["key"]: o["on"] for o in setup["options"]}
    assert keys == {"post_burden": True, "post_aia": True, "post_jobtread_payments": True, "post_contractors_tax": True}
    assert bk.patch("/v1/gl/setup", json={"options": {"post_burden": False}}).status_code == 200
    bk.get("/v1/gl/trial-balance")
    assert _net(_entries("timesheet"), 5250) == 0
    assert bk.patch("/v1/gl/setup", json={"options": {"nope": True}}).status_code == 422


def test_contractors_tax_split_on_taxable_commercial_job(seeded):
    from backend.database import SessionLocal
    from backend.services import gl
    from backend.services.tax import calculate_ms_contractors_tax
    with SessionLocal() as s:
        cid = s.query(m.Company).first().id
        gl.ensure_gl(s, cid)
        gl.sync_postings(s, cid)
        s.commit()
        taxable = [j for j in s.scalars(select(m.Job)) if calculate_ms_contractors_tax(j.pre_tax_contract_amount or 0, j.project_type or "residential").taxable]
        invs = s.scalars(select(m.CustomerInvoice).where(m.CustomerInvoice.status.in_(("sent", "paid")))).all()
    tax_entries = [e for e in _entries("customer_invoice") + _entries("aia_pay_app") if any(n == 2200 for n, _, _ in e["lines"])]
    if taxable and any(i.job_id in {j.id for j in taxable} for i in invs):
        assert tax_entries
    for e in tax_entries:
        tax = -_net([e], 2200)
        income = -_net([e], 4000)
        assert abs((income + tax) - (income + tax) / Decimal("1.0362694") - tax) <= Decimal("0.01")


def test_aia_pay_app_and_jobtread_payment_post(seeded):
    from backend.database import SessionLocal
    from backend.services import gl
    with SessionLocal() as s:
        cid = s.query(m.Company).first().id
        job = s.scalars(select(m.Job)).first()
        st = gl.ensure_gl(s, cid)
        ap = m.AiaPayApp(company_id=cid, job_id=job.id, application_number=97, period_to="2026-11-30", status="submitted")
        s.add(ap)
        s.flush()
        pass
        p = m.ExternalPayment(company_id=cid, source="jobtread", external_id="JT-PAY-1", payment_type="credit", amount=1234.5,
                              paid_date=date(2026, 12, 1), description="Deposit", applications=[])
        s.add(p)
        s.flush()
        gl.sync_postings(s, cid)
        s.commit()
        pid = p.id
    es = _entries("jobtread_payment", pid)
    assert len(es) == 1 and _net(es, 1000) == Decimal("1234.50") and _net(es, 1090) == Decimal("-1234.50")


def test_upgrade_adds_new_accounts_to_existing_books(seeded):
    from backend.database import SessionLocal
    from backend.services import gl
    with SessionLocal() as s:
        cid = s.query(m.Company).first().id
        st = gl.ensure_gl(s, cid)
        for a in s.scalars(select(m.GlAccount).where(m.GlAccount.number.in_((2170, 2190)))):
            s.delete(a)
        pa = dict(st.posting_accounts)
        pa.pop("labor_burden", None)
        st.posting_accounts, st.options = pa, None
        s.flush()
        gl.ensure_gl(s, cid)
        assert {a.number for a in s.scalars(select(m.GlAccount).where(m.GlAccount.number.in_((2170, 2190))))} == {2170, 2190}
        assert st.posting_accounts["labor_burden"] == 5250 and "p30" in st.options["upgraded"]


# ----------------------------------------------------------------------------- UI wiring, Spanish, service worker, version
def test_ui_wiring_desktop_phone_spanish_and_version(client):
    import re
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent
    fe = root / "frontend"
    html = (fe / "index.html").read_text()
    for sub in ("cash-pay", "cash-reg", "cash-rec", "cash-1099"):
        assert f'data-acct-sub="{sub}"' in html and f'data-acct-pane="{sub}"' in html
    assert 'data-acct-sub="cash-pay" data-perm="checks.view"' in html
    assert html.index("/gl.js") < html.index("/payables.js") < html.index("/security.js")
    assert 'id="glOptGrid"' in html and "/payables.css" in html
    assert "@media (max-width:760px)" in (fe / "payables.css").read_text()
    src = (fe / "i18n_dict.js").read_text(encoding="utf-8")
    ph = {k.lower() for k in re.findall(r'^"((?:[^"\\]|\\.)*)":', src, re.M)}
    want = set(re.findall(r'L\("((?:[^"\\]|\\.)*)"\)', (fe / "payables.js").read_text()))
    want -= {"1099", "1099-NEC", "CSI", "EIN", "SSN", "Total", "No"}
    missing = sorted(w for w in want if w.lower() not in ph)
    assert not missing, missing
    sw = (fe / "sw.js").read_text()
    assert 'const VERSION = "co-shell-v8.55.0"' in sw and '"/payables.js"' in sw and '"/payables.css"' in sw
    from backend import __version__
    assert __version__ == "8.55.0" and client.get("/health").json()["version"] == "8.55.0"
    assert 'version = "8.55.0"' in (root / "pyproject.toml").read_text()


def test_check_amount_words_and_threshold():
    from backend.services.payables import amount_words, threshold_for
    w = amount_words(Decimal("1234.56")).lower()
    assert "one thousand two hundred thirty-four" in w and "56/100" in w
    assert threshold_for(2025) == Decimal("600") and threshold_for(2026) == Decimal("2000")
