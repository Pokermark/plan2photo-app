"""Phase 32 (v8.16.0): Sage 100 Contractor-style Reports menu - balance sheet, income statement (period / YTD with
comparatives), trial balance, GL detail drilldown, AR / AP aging, vendor payment history, 1099 summary, job cost by job and
by CSI division / cost type, WIP schedule (over / under billing) and the payroll register. PDF + CSV exports, the new
Print right and the Reports window access items."""
import re
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

FRONTEND = Path(__file__).resolve().parents[1] / "frontend"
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


def _row(doc, **match):
    return next(r for r in doc["rows"] if all(r["c"].get(k) == v for k, v in match.items()))


def _groups(owner):
    return {g["role_template"] or g["name"]: g for g in owner.get("/v1/security").json()["groups"]}


# ----------------------------------------------------------------------------- menu + security
def test_menu_is_grouped_and_numbered_with_label_note(login):
    owner = login("owner")
    m = owner.get("/v1/reports").json()
    nums = [g["number"] for g in m["groups"]]
    assert nums == ["1", "2", "3", "4", "5"]
    keys = {i["key"]: i["number"] for g in m["groups"] for i in g["items"]}
    for k in ("trial-balance", "balance-sheet", "income-statement", "gl-detail", "ar-aging", "ap-aging", "vendor-payments",
              "1099-summary", "job-cost-summary", "job-cost-division", "wip-schedule", "payroll-register", "link:payroll"):
        assert k in keys, k
    assert keys["balance-sheet"].startswith("1.") and keys["wip-schedule"].startswith("4.") and keys["ap-aging"].startswith("3.")
    assert "labels only" in m["number_note"] and "not checked against Sage" in m["number_note"]
    assert m["can_print"] is True


def test_window_access_per_role(login):
    pm, field = login("pm"), login("field")
    m = pm.get("/v1/reports").json()
    keys = {i["key"] for g in m["groups"] for i in g["items"]}
    assert "job-cost-summary" in keys and "ap-aging" in keys and "balance-sheet" not in keys and "gl-detail" not in keys
    assert pm.get("/v1/reports/balance-sheet").status_code == 403
    assert pm.get("/v1/reports/income-statement").status_code == 403
    assert pm.get("/v1/reports/payroll-register").status_code == 403
    assert pm.get("/v1/reports/job-cost-summary").status_code == 200
    # PM may drill to job cost GL lines, but only for a job and only direct expense lines
    assert pm.get("/v1/reports/gl-detail").status_code == 403
    d = pm.get("/v1/reports/gl-detail", params={"job_id": 1, "start": "2000-01-01"}).json()
    assert d["params"]["account_type"] == "direct_expense" and len(d["rows"]) > 1
    assert field.get("/v1/reports/job-cost-summary").status_code == 403
    assert pm.get("/v1/reports/nope").status_code == 404
    from backend.auth import ROLE_PERMISSIONS as R
    rep = {"reports.financial", "reports.vendor", "reports.jobcost", "reports.print"}
    assert rep <= R["owner"] and rep <= R["bookkeeper"]
    assert "reports.financial" not in R["pm"] and {"reports.jobcost", "reports.vendor", "reports.print"} <= R["pm"]
    assert not rep & (R["superintendent"] | R["field"] | R["subcontractor"])


def test_print_right_controls_pdf_csv(login):
    owner, pm = login("owner"), login("pm")
    g = _groups(owner)
    assert g["pm"]["print"] is True and g["owner"]["print"] is True and g["superintendent"]["print"] is False
    pdf = pm.get("/v1/reports/job-cost-summary/pdf")
    assert pdf.status_code == 200 and pdf.content[:4] == b"%PDF"
    csvr = pm.get("/v1/reports/job-cost-summary/csv")
    assert csvr.status_code == 200 and "4.1 Job Cost Summary by Job" in csvr.text and "attachment" in csvr.headers["content-disposition"]
    assert owner.patch(f"/v1/security/groups/{g['pm']['id']}", json={"print": False}).status_code == 200
    pm2 = login("pm")
    assert pm2.get("/v1/reports").json()["can_print"] is False
    assert pm2.get("/v1/reports/job-cost-summary").json()["can_print"] is False
    r = pm2.get("/v1/reports/job-cost-summary/pdf")
    assert r.status_code == 403 and "Print right" in r.json()["detail"]
    assert pm2.get("/v1/reports/job-cost-summary/csv").status_code == 403
    assert pm2.get("/v1/reports/job-cost-summary").status_code == 200        # viewing still works
    new = owner.post("/v1/security/groups", json={"name": "Report viewers"}).json()
    assert new["print"] is False
    from backend.services import security
    assert security.RIGHT_COL["print"] == "can_print_reports" and security.ITEM_RIGHT["reports.print"] == "print"


def test_older_groups_keep_printing_and_migration_column(seeded):
    from backend import models as m
    from backend.database import STARTUP_COLUMNS
    from backend.services import security
    assert ("security_groups", "can_print_reports") in {(t, c) for t, c, _typ, _d in STARTUP_COLUMNS}
    g = m.SecurityGroup(can_print_reports=None)
    assert security.has_right(g, "print") is True
    g.can_print_reports = False
    assert security.has_right(g, "print") is False
    g.can_print_checks = None
    assert security.has_right(g, "print_checks") is False


def test_restricted_gl_sources_block_full_statements(login):
    owner = login("owner")
    g = _groups(owner)
    owner.patch(f"/v1/security/groups/{g['bookkeeper']['id']}", json={"gl_sources": ["SC"]})
    bk = login("bookkeeper")
    for k in ("balance-sheet", "income-statement", "trial-balance"):
        assert bk.get(f"/v1/reports/{k}").status_code == 403
    d = bk.get("/v1/reports/gl-detail", params={"start": "2000-01-01"}).json()
    srcs = {r["c"]["source"].split()[0] for r in d["rows"] if r["t"] == "row"}
    assert srcs <= {"SC"} and srcs
    assert any("only sees" in n for n in d["notes"])


# ----------------------------------------------------------------------------- financial statements
def test_balance_sheet_balances_and_ties_to_income_statement(login):
    bk = login("bookkeeper")
    bs = bk.get("/v1/reports/balance-sheet").json()
    assert bs["number"] == "1.2" and bs["title"] == "Balance Sheet"
    assets = _row(bs, name="Total Assets")["c"]["amount"]
    le = _row(bs, name="Total Liabilities & Equity")["c"]["amount"]
    assert assets == pytest.approx(le)
    ni = _row(bs, name="Current year net income (loss)")
    assert ni["drill"]["key"] == "income-statement"
    inc = bk.get("/v1/reports/income-statement", params=ni["drill"]["params"]).json()
    assert _row(inc, name="Net Income (Loss)")["c"]["ytd"] == pytest.approx(ni["c"]["amount"])
    # trial balance link: same numbers as the GL screen
    tb = bk.get("/v1/reports/trial-balance").json()
    gl = bk.get("/v1/gl/trial-balance").json()
    tot = _row(tb, name="Totals")["c"]
    assert tot["debit"] == pytest.approx(gl["total_debit"]) and tot["credit"] == pytest.approx(gl["total_credit"])
    # comparative column + change
    assert [c["key"] for c in bs["columns"]][-2:] == ["compare", "change"]
    none = bk.get("/v1/reports/balance-sheet", params={"compare_as_of": "none"}).json()
    assert "compare" not in [c["key"] for c in none["columns"]]
    old = bk.get("/v1/reports/balance-sheet", params={"as_of": "2020-01-31"}).json()
    assert _row(old, name="Total Assets")["c"]["amount"] == 0


def test_income_statement_period_ytd_comparatives_and_drilldown(login):
    bk = login("bookkeeper")
    today = date.today()
    d = bk.get("/v1/reports/income-statement", params={"start": "2026-11-01", "end": today.isoformat()}).json()
    keys = [c["key"] for c in d["columns"]]
    assert keys == ["number", "name", "period", "period_pct", "period_cmp", "ytd", "ytd_pct", "ytd_cmp", "ytd_change"]
    assert d["params"]["compare"] == "prior_year"
    acct_rows = [r for r in d["rows"] if r["t"] == "row"]
    assert acct_rows
    for r in acct_rows:
        g = bk.get("/v1/reports/gl-detail", params=r["drill"]["params"]).json()
        tot = _row(g, description="Totals")["c"]
        net = Decimal(str(tot["debit"])) - Decimal(str(tot["credit"]))
        sign = -1 if 4000 <= r["c"]["number"] < 5000 else 1
        assert float(net * sign) == pytest.approx(r["c"]["period"]), r["c"]
        assert g["rows"][-2]["drill"]["kind"] == "entry"
    exp = sum(r["c"]["period"] for r in acct_rows if r["c"]["number"] >= 5000)
    inc = sum(r["c"]["period"] for r in acct_rows if r["c"]["number"] < 5000)
    assert _row(d, name="Net Income (Loss)")["c"]["period"] == pytest.approx(inc - exp)
    pp = bk.get("/v1/reports/income-statement", params={"start": "2026-11-01", "end": "2026-11-30", "compare": "prior_period"}).json()
    assert "2026-10-02" in pp["subtitle"] and "2026-10-31" in pp["subtitle"]
    nc = bk.get("/v1/reports/income-statement", params={"compare": "none"}).json()
    assert "period_cmp" not in [c["key"] for c in nc["columns"]]
    assert bk.get("/v1/reports/income-statement", params={"start": "2026-12-31", "end": "2026-01-01"}).status_code == 422
    assert bk.get("/v1/reports/income-statement", params={"compare": "bogus"}).status_code == 422
    assert bk.get("/v1/reports/income-statement", params={"end": "13/45/2026"}).status_code == 422


def test_gl_detail_filters_and_running_balance(login):
    bk = login("bookkeeper")
    d = bk.get("/v1/reports/gl-detail", params={"account": 5100, "start": "2000-01-01"}).json()
    rows = [r for r in d["rows"] if r["t"] == "row"]
    assert rows and d["rows"][0]["c"]["description"] == "Beginning balance"
    run = 0.0
    for r in rows:
        run += (r["c"]["debit"] or 0) - (r["c"]["credit"] or 0)
        assert r["c"]["balance"] == pytest.approx(run)
    ct = bk.get("/v1/reports/gl-detail", params={"cost_type": 2, "start": "2000-01-01"}).json()
    assert all(r["c"]["cost_type"].startswith("2 ") for r in ct["rows"] if r["t"] == "row")
    assert bk.get("/v1/reports/gl-detail", params={"cost_type": 9}).status_code == 422
    assert bk.get("/v1/reports/gl-detail", params={"source": "ZZ"}).status_code == 422


# ----------------------------------------------------------------------------- job cost
def test_job_cost_summary_matches_wip_and_ms_tax_rule(login):
    owner = login("owner")
    d = owner.get("/v1/reports/job-cost-summary", params={"start": "2000-01-01"}).json()
    wip = {w["job_number"]: w for w in owner.get("/v1/accounting/wip").json()["jobs"]}
    rows = [r for r in d["rows"] if r["t"] == "row"]
    assert len(rows) == len(wip)
    for r in rows:
        w = wip[r["c"]["job"]]
        assert r["c"]["budget"] == pytest.approx(w["revised_budget"]) and r["c"]["actual"] == pytest.approx(w["actual_cost"])
        assert r["c"]["committed"] == pytest.approx(w["committed"]) and r["c"]["complete"] == pytest.approx(w["percent_complete"])
        assert r["c"]["variance"] == pytest.approx(w["revised_budget"] - w["projected_final_cost"])
        if w["project_type"] == "commercial" and w["revised_contract"] > 10000:
            assert r["c"]["ms_tax"] == pytest.approx(round(w["revised_contract"] * 0.0362694, 2), abs=0.02)
        else:
            assert r["c"]["ms_tax"] is None
        # posted-in-period drill = GL direct expense lines for the job
        g = owner.get("/v1/reports/gl-detail", params=r["cdrill"]["period"]["params"]).json()
        assert _row(g, description="Totals")["c"]["debit"] - _row(g, description="Totals")["c"]["credit"] == pytest.approx(r["c"]["period"])
        assert r["drill"]["key"] == "job-cost-division"
    tot = _row(d, job="Totals")["c"]
    assert tot["actual"] == pytest.approx(sum(r["c"]["actual"] for r in rows))
    assert any("1.0362694" in n for n in d["notes"])


def test_job_cost_summary_hides_contract_without_costing_full(login):
    owner = login("owner")
    g = _groups(owner)
    owner.put("/v1/security/menu/costing.full", json={"group_ids": [g["owner"]["id"]]})
    pm = login("pm")
    d = pm.get("/v1/reports/job-cost-summary").json()
    keys = [c["key"] for c in d["columns"]]
    assert "contract" not in keys and "ms_tax" not in keys and "complete" not in keys
    assert pm.get("/v1/reports/wip-schedule").status_code == 403


def test_job_cost_by_division_and_cost_type(login):
    owner = login("owner")
    d = owner.get("/v1/reports/job-cost-division", params={"job_id": 1, "start": "2000-01-01"}).json()
    assert d["params"]["job_id"] == 1 and d["options"]["jobs"]
    led = owner.get("/v1/jobs/1/accounting/ledger").json() if owner.get("/v1/jobs/1/accounting/ledger").status_code == 200 else None
    divs = [r for r in d["rows"] if r["t"] == "row" and r["c"]["code"] and len(r["c"]["code"]) == 2]
    tot = _row(d, name="Job totals")["c"]
    assert sum(r["c"]["actual"] for r in divs) == pytest.approx(tot["actual"])
    assert sum(r["c"]["budget"] for r in divs) == pytest.approx(tot["budget"])
    # indented cost-type rows add up to their division's actual
    i = 0
    rows = d["rows"]
    while i < len(rows):
        r = rows[i]
        if r in divs:
            j, s = i + 1, 0.0
            while j < len(rows) and rows[j]["t"] == "detail":
                s += rows[j]["c"]["actual"]
                j += 1
            if j > i + 1:
                assert s == pytest.approx(r["c"]["actual"])
        i += 1
    # GL period column ties to the GL lines for job + CSI division
    for r in divs:
        g = owner.get("/v1/reports/gl-detail", params=r["drill"]["params"]).json()
        t = _row(g, description="Totals")["c"]
        assert t["debit"] - t["credit"] == pytest.approx(r["c"]["period"])
    assert any(r.get("label") == "By cost type (whole job)" for r in d["rows"])
    if led:
        assert tot["actual"] == pytest.approx(led["summary"]["actual"])
    assert owner.get("/v1/reports/job-cost-division", params={"job_id": 99999}).status_code == 404


def test_wip_schedule_over_under_and_backdated(login):
    owner = login("owner")
    d = owner.get("/v1/reports/wip-schedule").json()
    for r in (r for r in d["rows"] if r["t"] == "row"):
        c = r["c"]
        ou = c["billed"] - c["earned"]
        assert (c["over"] or 0) - (c["under"] or 0) == pytest.approx(ou, abs=0.01)
        assert c["earned"] == pytest.approx(round(c["contract"] * c["complete"] / 100, 2), abs=c["contract"] * 0.0006 + 0.02)
    assert any("As of today" in n for n in d["notes"])
    old = owner.get("/v1/reports/wip-schedule", params={"as_of": "2026-01-01"}).json()
    assert any("Back-dated" in n for n in old["notes"])
    assert all(r["c"]["cost"] == 0 for r in old["rows"] if r["t"] == "row")


# ----------------------------------------------------------------------------- vendors / AR / payroll
def test_aging_reports_tie_to_aging_screens(login):
    bk = login("bookkeeper")
    ap = bk.get("/v1/reports/ap-aging").json()
    from backend.database import SessionLocal
    from backend.services import aia_aging
    from backend import models as m
    from sqlalchemy import select
    with SessionLocal() as s:
        cid = s.scalar(select(m.Company.id))
        ref = aia_aging.ap_aging(s, cid)["totals"]
        refar = aia_aging.ar_aging(s, cid)["totals"]
    t = _row(ap, party="Totals")["c"]
    assert t["total"] == pytest.approx(ref["total"]) and t["retainage"] == pytest.approx(ref["retainage"])
    subs = [r for r in ap["rows"] if r["t"] == "sub"]
    assert sum(r["c"]["total"] for r in subs) == pytest.approx(t["total"])
    ar = bk.get("/v1/reports/ar-aging").json()
    assert _row(ar, party="Totals")["c"]["total"] == pytest.approx(refar["total"])


def test_vendor_payment_history_1099_and_payroll_register(login):
    bk = login("bookkeeper")
    rec = next(x for x in bk.get("/v1/payables/open").json() if x["item_type"] == "receipt")
    p = bk.post("/v1/payables/pay", json={"items": [{"item_type": "receipt", "item_id": rec["item_id"], "amount": 100}],
                                          "cash_account": 1000, "method": "check"}).json()["payments"][0]
    bk.post("/v1/checks/print", json={"ids": [p["id"]]})
    d = bk.get("/v1/reports/vendor-payments").json()
    row = next(r for r in d["rows"] if r["t"] == "row" and r["c"]["amount"] == 100)
    assert row["drill"]["kind"] == "entry"
    e = bk.get(f"/v1/gl/journal/{row['drill']['id']}").json()
    assert e["source"] == "CD"
    assert _row(d, memo="Total paid")["c"]["amount"] >= 100
    v = bk.get("/v1/reports/vendor-payments", params={"vendor": "zzzz-nobody"}).json()
    assert _row(v, memo="Total paid")["c"]["amount"] == 0
    t = bk.get("/v1/reports/1099-summary", params={"year": date.today().year}).json()
    assert t["params"]["year"] == date.today().year
    for r in t["rows"]:
        if r["t"] == "row" and r["c"]["tin"]:
            assert not re.fullmatch(r"\d{2}-?\d{7}|\d{3}-?\d{2}-?\d{4}", r["c"]["tin"])      # masked
    assert bk.get("/v1/reports/1099-summary", params={"year": 1800}).status_code == 422
    pr = bk.get("/v1/reports/payroll-register", params={"start": "2000-01-01"}).json()
    assert pr["number"] == "5.1" and _row(pr, employee="Totals")


def test_every_report_exports_pdf_and_csv(login):
    owner = login("owner")
    from backend.services import reports
    for k in reports.RUNNERS:
        pdf = owner.get(f"/v1/reports/{k}/pdf")
        assert pdf.status_code == 200 and pdf.content[:4] == b"%PDF", k
        assert "inline" in pdf.headers["content-disposition"]
        c = owner.get(f"/v1/reports/{k}/csv")
        assert c.status_code == 200 and c.headers["content-type"].startswith("text/csv"), k
        assert "labels only" in c.text
    # the old 1099 routes keep working next to the new /reports/{key} routes
    assert owner.get("/v1/reports/1099", params={"year": 2026}).status_code == 200


# ----------------------------------------------------------------------------- UI, Spanish, version
def test_reports_tab_assets_and_print_css():
    html = (FRONTEND / "index.html").read_text()
    assert 'data-tab="reports"' in html and 'id="tab-reports"' in html and '/reports.js"' in html and '/reports.css"' in html
    sw = (FRONTEND / "sw.js").read_text()
    assert '"/reports.js"' in sw and '"/reports.css"' in sw and 'co-shell-v8.45.0' in sw
    css = (FRONTEND / "reports.css").read_text()
    assert "@media print" in css and "max-width:759px" in css
    js = (FRONTEND / "reports.js").read_text()
    assert "/pdf?" in js and "/csv?" in js and "window.print()" in js and "openEntry" in js
    assert '"reports"' in (FRONTEND / "tabbar.js").read_text()
    assert '["print", L("Print")]' in (FRONTEND / "security.js").read_text()


def test_spanish_for_reports_strings(seeded):
    src = (FRONTEND / "i18n_dict.js").read_text(encoding="utf-8")
    ph = {k.lower() for k in re.findall(r'^"((?:[^"\\]|\\.)*)":', src, re.M)}
    from backend.services import reports, security
    want = set(re.findall(r'L\("((?:[^"\\]|\\.)*)"\)', (FRONTEND / "reports.js").read_text()))
    for k, num, g, title, perms, desc, fl in reports.CATALOG:
        want |= {title, desc}
    want |= {t for _, t in reports.GROUPS} | {x[2] for x in reports.LINKS}
    want |= {lbl for a, _k, lbl, _r in security.ITEMS if a == "Reports"} | {"Reports"}
    want -= {"Total", "Material", "No"}
    missing = sorted(w for w in want if w.lower() not in ph)
    assert not missing, missing
    assert '"Reports": "Reportes"' in src


def test_version_8_16_0(client):
    from backend import __version__
    assert __version__ == "8.45.0"
    assert client.get("/health").json()["version"] == "8.45.0"
