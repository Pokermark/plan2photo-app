"""v8.28.0 (Dec 15 round): bank statement import + auto-match for 1-5 Bank Reconciliation, printable Change Order /
Purchase Order / Subcontract PDFs, subcontract change orders, the Calhoun Field "My hours this week" card, Spanish fixes."""
import io
import re
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from backend import models as m
from backend.services import bank_import as bi

ROOT = Path(__file__).resolve().parent.parent
FE = ROOT / "frontend"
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


def _pdf_text(b: bytes) -> str:
    from pypdf import PdfReader
    return "\n".join(p.extract_text() or "" for p in PdfReader(io.BytesIO(b)).pages)


def test_parse_csv_amount_column_with_preamble_and_balance():
    text = ("Account,Business Checking ****1234\nExported,12/15/2026\n\n"
            "Date,Description,Check Number,Amount,Balance\n"
            "12/01/2026,DEPOSIT,,\"1,500.00\",3500.00\n"
            "12/03/2026,CHECK 1042,1042,(250.00),3250.00\n"
            "12/05/2026,SERVICE FEE,,-12.50,3237.50\n"
            "not a row,,,,\n")
    st = bi.parse_statement(text, "stmt.csv")
    assert st["format"] == "csv" and len(st["rows"]) == 3 and st["skipped"] == 1
    r = st["rows"]
    assert r[0]["amount"] == Decimal("1500.00") and r[1]["amount"] == Decimal("-250.00") and r[1]["check_number"] == "1042"
    assert r[2]["amount"] == Decimal("-12.50") and st["ending_balance"] == Decimal("3237.50")


def test_parse_csv_debit_credit_columns_newest_first_and_check_in_description():
    text = ("Posting Date,Description,Debit,Credit,Running Balance\n"
            "2026-12-09,CHK #001077,95.10,,900.00\n"
            "2026-12-02,ACH DEPOSIT OWNER DRAW 1,,995.10,995.10\n")
    st = bi.parse_statement(text)
    assert [x["amount"] for x in st["rows"]] == [Decimal("-95.10"), Decimal("995.10")]
    assert st["rows"][0]["check_number"] == "1077" and st["ending_balance"] == Decimal("900.00")


def test_parse_ofx_and_bad_files():
    ofx = ("OFXHEADER:100\n<OFX><BANKMSGSRSV1><STMTTRNRS><STMTRS><BANKTRANLIST>"
           "<STMTTRN><TRNTYPE>CHECK<DTPOSTED>20261204120000<TRNAMT>-40.00<CHECKNUM>9001<NAME>HANCOCK BANK</STMTTRN>"
           "<STMTTRN><TRNTYPE>CREDIT<DTPOSTED>20261206<TRNAMT>125.00<NAME>DEPOSIT<MEMO>MOBILE</STMTTRN>"
           "</BANKTRANLIST><LEDGERBAL><BALAMT>1085.00<DTASOF>20261210</LEDGERBAL></STMTRS></STMTTRNRS></BANKMSGSRSV1></OFX>")
    st = bi.parse_statement(ofx, "x.qfx")
    assert st["format"] == "ofx" and len(st["rows"]) == 2 and st["rows"][0]["check_number"] == "9001"
    assert st["rows"][1]["description"] == "DEPOSIT - MOBILE" and st["ending_balance"] == Decimal("1085.00")
    from backend.services.operations import ValidationError
    for bad in ("", "just,some\nwords,here\n", "OFXHEADER:100\n<OFX></OFX>"):
        with pytest.raises(ValidationError):
            bi.parse_statement(bad)
    assert bi._money("$1,234.56") == Decimal("1234.56") and bi._money("12.00-") == Decimal("-12.00") and bi._money("x") is None
    assert bi._date("12/5/26") == date(2026, 12, 5) and bi._date("2026-12-05T00:00") == date(2026, 12, 5)


def test_bank_import_matches_checks_and_amounts_and_saves_nothing(login):
    bk = login("bookkeeper")
    today = date.today()
    a = bk.post("/v1/checks", json={"payee": "Hancock Bank", "method": "manual", "check_number": 9101,
                                    "gl_lines": [{"account": 8900, "amount": 40}]})
    assert a.status_code in (200, 201), a.text
    b = bk.post("/v1/checks", json={"payee": "Coast Fuel", "method": "manual", "check_number": 9102,
                                    "gl_lines": [{"account": 8900, "amount": 77.25}]})
    assert b.status_code in (200, 201), b.text
    from backend.database import SessionLocal
    with SessionLocal() as s:
        before = s.scalar(select(func.count()).select_from(m.BankCleared))
    d1 = today.strftime("%m/%d/%Y")
    later = (today + timedelta(days=40)).strftime("%m/%d/%Y")
    csv = ("Date,Description,Check Number,Amount\n"
           + d1 + ",CHECK 9101,9101,-40.00\n"
           + d1 + ",POS COAST FUEL,,-77.25\n"
           + d1 + ",MONTHLY SERVICE FEE,,-15.00\n"
           + later + ",LATER,,-1.00\n")
    r = bk.post("/v1/bankrec/import", json={"cash_account": 1000, "statement_date": today.isoformat(), "text": csv, "filename": "s.csv"})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["bank_lines"] == 3 and d["after_statement_date"] == 1 and d["unmatched_bank"] == 1
    hows = {x["description"]: (x["match"] or {}).get("how") for x in d["rows"]}
    assert hows["CHECK 9101"] == "check" and hows["POS COAST FUEL"] == "amount_date" and hows["MONTHLY SERVICE FEE"] is None
    assert d["matched_sure"] == 2 and len(d["sure_line_ids"]) == 2
    st = bk.get("/v1/bankrec", params={"cash_account": 1000}).json()
    ids = {x["line_id"] for x in st["lines"]}
    assert set(d["sure_line_ids"]) <= ids
    with SessionLocal() as s:
        assert s.scalar(select(func.count()).select_from(m.BankCleared)) == before
    assert login("pm").post("/v1/bankrec/import", json={"cash_account": 1000, "statement_date": today.isoformat(),
                                                         "text": csv}).status_code == 403
    assert bk.post("/v1/bankrec/import", json={"cash_account": 1000, "statement_date": today.isoformat(),
                                                "text": "nothing useful"}).status_code == 422


def test_bank_import_tie_is_flagged_not_sure(login):
    bk = login("bookkeeper")
    today = date.today()
    for n in (9201, 9202):
        assert bk.post("/v1/checks", json={"payee": "Same Amt", "method": "manual", "check_number": n,
                                           "gl_lines": [{"account": 8900, "amount": 33.33}]}).status_code in (200, 201)
    csv = "Date,Description,Amount\n" + today.isoformat() + ",WITHDRAWAL,-33.33\n"
    d = bk.post("/v1/bankrec/import", json={"cash_account": 1000, "statement_date": today.isoformat(), "text": csv}).json()
    assert d["matched"] == 1 and d["matched_check"] == 1 and d["matched_sure"] == 0


def test_change_order_pdf_math_and_permissions(login):
    o = login("owner")
    cos = o.get("/v1/change-orders").json()
    pend = next(c for c in cos if c["status"] == "submitted")
    r = o.get("/v1/change-orders/%d/pdf" % pend["id"])
    assert r.status_code == 200 and r.content[:4] == b"%PDF" and "Change-Order" in r.headers["content-disposition"]
    t = _pdf_text(r.content)
    k = o.get("/v1/jobs/%d/contract" % pend["job_id"]).json()
    assert "CHANGE ORDER" in t and pend["co_number"] in t and "Owner:" in t
    before = Decimal(str(k["revised_pre_tax"]))
    after = before + Decimal(str(pend["pre_tax_amount"]))
    assert f"{before:,.2f}" in t and f"{after:,.2f}" in t
    if k["project_type"] == "commercial":
        tax = (after * Decimal("0.0362694")).quantize(Decimal("0.01"))
        assert f"{tax:,.2f}" in t and f"{after + tax:,.2f}" in t
    for c in cos:
        assert o.get("/v1/change-orders/%d/pdf" % c["id"]).status_code == 200
    assert o.get("/v1/change-orders/99999/pdf").status_code == 404
    assert login("field").get("/v1/change-orders/%d/pdf" % pend["id"]).status_code == 403


def test_commitment_and_subcontract_pdfs(login):
    o = login("owner")
    job = o.get("/v1/jobs").json()[0]
    c = o.post("/v1/jobs/%d/commitments" % job["id"], json={"kind": "po", "vendor_name": "Gulf Coast Lumber", "csi_division": "06",
                                                            "original_amount": "4200", "description": "Framing package"})
    assert c.status_code == 201, c.text
    r = o.get("/v1/commitments/%d/pdf" % c.json()["id"])
    assert r.status_code == 200 and r.content[:4] == b"%PDF"
    t = _pdf_text(r.content)
    assert "PURCHASE ORDER" in t and "Gulf Coast Lumber" in t and "4,200.00" in t and "PO number" in t
    sub = o.get("/v1/subcontracts?job_id=%d" % job["id"]).json()[0]
    r = o.get("/v1/subcontracts/%d/pdf" % sub["id"])
    assert r.status_code == 200
    t = _pdf_text(r.content)
    assert "SUBCONTRACT" in t and sub["subcontractor_name"] in t and "lien waiver" in t
    assert login("field").get("/v1/subcontracts/%d/pdf" % sub["id"]).status_code == 403


def test_sub_change_order_lifecycle(login):
    o = login("owner")
    job = o.get("/v1/jobs").json()[0]
    sub = o.get("/v1/subcontracts?job_id=%d" % job["id"]).json()[0]
    sid = sub["id"]
    amt0 = Decimal(str(sub["contract_amount"]))
    r = o.post("/v1/subcontracts/%d/change-orders" % sid, json={"amount": "1,250.00", "description": "Add 6 heads"})
    assert r.status_code == 201, r.text
    sc = r.json()
    assert sc["label"] == "SCO-001" and sc["status"] == "pending"
    s1 = o.get("/v1/subcontracts/%d" % sid).json()
    assert Decimal(str(s1["contract_amount"])) == amt0 and s1["pending_change_count"] == 1
    a = o.post("/v1/sub-change-orders/%d/approve" % sc["id"])
    assert a.status_code == 200 and a.json()["contract_before"] == float(amt0)
    s2 = o.get("/v1/subcontracts/%d" % sid).json()
    assert Decimal(str(s2["contract_amount"])) == amt0 + Decimal("1250") and s2["original_amount"] == float(amt0)
    assert s2["approved_changes"] == 1250.0
    assert o.post("/v1/sub-change-orders/%d/approve" % sc["id"]).status_code == 409
    t = _pdf_text(o.get("/v1/subcontracts/%d/pdf" % sid).content)
    assert f"{amt0:,.2f}" in t and "1,250.00" in t
    billed = Decimal(str(s2["billed_to_date"]))
    big = -(Decimal(str(s2["contract_amount"])) - billed + 100)
    d = o.post("/v1/subcontracts/%d/change-orders" % sid, json={"amount": str(big), "description": "Too big a deduct"}).json()
    assert o.post("/v1/sub-change-orders/%d/approve" % d["id"]).status_code == 422
    assert o.post("/v1/sub-change-orders/%d/void" % d["id"], json={"note": "entered wrong"}).json()["status"] == "void"
    v = o.post("/v1/sub-change-orders/%d/void" % sc["id"], json={})
    assert v.status_code == 200 and v.json()["status"] == "void"
    assert Decimal(str(o.get("/v1/subcontracts/%d" % sid).json()["contract_amount"])) == amt0
    lst = o.get("/v1/sub-change-orders?job_id=%d" % job["id"]).json()
    assert [x["status"] for x in lst] == ["void", "void"] and lst[1]["label"] == "SCO-002"
    assert o.post("/v1/subcontracts/%d/change-orders" % sid, json={"amount": "0", "description": "x"}).status_code == 422
    assert o.post("/v1/subcontracts/%d/change-orders" % sid, json={"amount": "5", "description": " "}).status_code == 422
    assert login("field").post("/v1/subcontracts/%d/change-orders" % sid, json={"amount": "5", "description": "x"}).status_code == 403
    assert login("bookkeeper").post("/v1/sub-change-orders/%d/approve" % sc["id"]).status_code == 403


def test_sub_change_order_table_is_additive():
    t = m.SubcontractChangeOrder.__table__
    assert t.name == "subcontract_change_orders" and {"contract_before", "amount", "status"} <= set(t.c.keys())


def test_field_my_week_counts_own_punches(seeded):
    from backend.database import SessionLocal
    from backend.auth import Principal
    from backend.services import field_app
    with SessionLocal() as s:
        u = s.scalar(select(m.UserAccount).where(m.UserAccount.username == "field@demo.local"))
        job = s.scalar(select(m.Job).order_by(m.Job.id))
        now = datetime(2026, 12, 16, 20, 0, tzinfo=timezone.utc)
        mon = datetime(2026, 12, 14, 13, 0, tzinfo=timezone.utc)
        for pu in list(s.scalars(select(m.TimePunch).where(m.TimePunch.crew_member_id == u.employee_id))):
            s.delete(pu)
        s.flush()
        s.add(m.TimePunch(company_id=job.company_id, job_id=job.id, crew_member_id=u.employee_id, user_id=u.id, csi_division="09",
                          clock_in_at=mon, clock_out_at=mon + timedelta(hours=9), break_minutes=60, status="completed"))
        s.add(m.TimePunch(company_id=job.company_id, job_id=job.id, crew_member_id=u.employee_id, user_id=u.id, csi_division="09",
                          clock_in_at=now - timedelta(hours=2), status="active"))
        s.add(m.TimePunch(company_id=job.company_id, job_id=job.id, crew_member_id=u.employee_id, user_id=u.id, csi_division="09",
                          clock_in_at=mon - timedelta(days=3), clock_out_at=mon - timedelta(days=3) + timedelta(hours=5), status="completed"))
        s.flush()
        import types
        p = types.SimpleNamespace(company_id=job.company_id, user_id=u.id, employee_id=u.employee_id)
        w = field_app.my_week(s, p, 0, now=now)
        assert w["week_start"] == "2026-12-14" and w["week_end"] == "2026-12-20" and w["linked"]
        assert w["days"][0]["hours"] == 8.0 and w["days"][2]["hours"] == 2.0 and w["total_hours"] == 10.0
        assert w["open_punch"] and w["overtime_hours"] == 0 and w["pending_hours"] == 8.0
        last = field_app.my_week(s, p, -1, now=now)
        assert last["week_start"] == "2026-12-07" and last["total_hours"] == 5.0
        s.rollback()
    assert field_app.route_allowed("GET", "/v1/field/my-week")


def test_field_my_week_endpoint(login):
    f = login("field")
    r = f.get("/v1/field/my-week")
    assert r.status_code == 200 and len(r.json()["days"]) == 7
    assert f.get("/v1/field/my-week?offset=1").status_code == 422


def test_ui_wiring_and_spanish():
    html = (FE / "index.html").read_text()
    assert 'id="recFile"' in html and 'id="recImport"' in html and 'id="scoForm"' in html and 'id="scoTable"' in html
    fh = (FE / "field.html").read_text()
    assert 'id="myWeek"' in fh and 'id="wkPrev"' in fh
    assert "/v1/field/my-week" in (FE / "field.js").read_text()
    assert "data-cmt-pdf" in (FE / "accounting.js").read_text()
    cs = (FE / "cos_subs.js").read_text()
    assert "/v1/change-orders/" in cs and "/pdf" in cs and "/v1/sub-change-orders" in cs and "data-newsco" in cs
    src = (FE / "i18n_dict.js").read_text(encoding="utf-8")
    ph = {k.lower() for k in re.findall(r'^"((?:[^"\\]|\\.)*)":', src, re.M)}
    want = set(re.findall(r'L\("((?:[^"\\]|\\.)*)"\)', (FE / "payables.js").read_text()))
    want -= {"1099", "1099-NEC", "CSI", "EIN", "SSN", "Total", "No"}
    assert not sorted(w for w in want if w.lower() not in ph)
    for s in ("Sub Change Orders", "+ Add Change", "Import bank statement", "Compliant Subs", "Procurement Risk",
              "No takeoff items yet. Click + New item.", "Tap or click any", "underlined number", "Open AR"):
        assert s.lower() in ph, s
    fi = (FE / "field_i18n.js").read_text(encoding="utf-8")
    en, es = fi.split("var ES = {", 1)
    for k in ("wkThis", "wkTotal", "wkOt", "wkNote", "d0", "d6"):
        assert ('"%s"' % k) in en and ('"%s"' % k) in es
