"""Phase 27 (v8.11.0): Sage 100 Contractor-style security (security groups, Group 1-5 per user, window / menu / command
access with Save / Delete / Void / Chg Period / Print Checks rights, GL Transaction Source Security) and a Sage-style
numbered chart of accounts + double-entry general ledger fed by the existing subledgers (QuickBooks sync untouched)."""
import json
import re
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend import models as m

ROOT = Path(__file__).resolve().parent.parent
FRONTEND = ROOT / "frontend"
PW = {"owner": ("owner@demo.local", "Demo-Owner-2026"), "pm": ("pm@demo.local", "Demo-PM-2026"),
      "bookkeeper": ("bookkeeper@demo.local", "Demo-Books-2026"),
      "superintendent": ("super@demo.local", "Demo-Super-2026"), "field": ("field@demo.local", "Demo-Field-2026")}


@pytest.fixture()
def app_(seeded, monkeypatch):
    monkeypatch.setenv("CONTRACTOR_OPS_AUTH_REQUIRED", "true")
    from backend.api.main import app
    return app


@pytest.fixture()
def login(app_):
    made = []

    def _login(role):
        c = TestClient(app_)
        c.__enter__()
        made.append(c)
        u, pw = PW[role]
        assert c.post("/v1/auth/login", json={"username": u, "password": pw}).status_code == 200
        return c
    yield _login
    for c in made:
        c.__exit__(None, None, None)


def _uid(c):
    return c.get("/v1/auth/me").json()["user_id"]


def _groups(owner):
    return {g["role_template"] or g["name"]: g for g in owner.get("/v1/security").json()["groups"]}


# ----------------------------------------------------------------------------- security: defaults keep access exactly
def test_default_groups_reproduce_every_role_exactly(seeded):
    from backend import auth
    from backend.database import SessionLocal
    with SessionLocal() as s:
        sub = auth.create_user(s, s.query(m.Company).first().id, username="sub@x.local", password="Sub-Portal-2026",
                               role="subcontractor")
        s.flush()
        for u in s.query(m.UserAccount).all():
            assert auth.principal_for_user(u).permissions == auth.ROLE_PERMISSIONS[u.role], u.role
        assert sub.role == "subcontractor"
        s.commit()


def test_me_reports_same_permissions_as_before(login):
    from backend.auth import ROLE_PERMISSIONS
    for role in PW:
        me = login(role).get("/v1/auth/me").json()
        assert set(me["permissions"]) == ROLE_PERMISSIONS[role]
        assert me["is_company_admin"] == (role == "owner")


def test_new_accounting_areas_only_go_to_owner_bookkeeper_and_pm_ap_ar():
    from backend.auth import ROLE_PERMISSIONS as R
    gl = {"gl.view", "gl.journal", "gl.accounts", "gl.periods", "gl.void", "checks.print", "payroll.enter"}
    assert gl <= R["owner"] and gl <= R["bookkeeper"]
    assert not gl & R["pm"] and {"ap.view", "ap.enter", "ar.view", "ar.enter"} <= R["pm"]
    for role in ("superintendent", "field", "subcontractor"):
        assert not (gl | {"ap.view", "ar.view", "security.manage"}) & R[role]
    assert "security.manage" in R["owner"] and "security.manage" not in R["pm"] | R["bookkeeper"]


def test_six_default_groups_with_sage_rights(login):
    owner = login("owner")
    d = owner.get("/v1/security").json()
    assert [r["label"] for r in d["rights"]] == ["Save", "Delete", "Void", "Chg Period", "Print Checks", "Print"]   # Print: Phase 32 reports
    g = {x["role_template"]: x for x in d["groups"]}
    assert set(g) == {"owner", "pm", "bookkeeper", "superintendent", "field", "subcontractor"}
    assert [g[r]["group_number"] for r in ("owner", "pm", "bookkeeper", "superintendent", "field", "subcontractor")] == [1, 2, 3, 4, 5, 6]
    assert all(g["owner"][r] for r in ("save", "delete", "void", "chg_period", "print_checks"))
    assert g["field"]["save"] and not g["field"]["delete"] and not g["field"]["void"]
    assert not any(g["subcontractor"][r] for r in ("save", "delete", "void", "chg_period", "print_checks"))
    assert d["max_user_groups"] == 5 and set(d["gl_sources"]) == {"JE", "AR", "CR", "AP", "CD", "SC", "PR"}
    items = {i["key"]: i for i in d["items"]}
    assert items["gl.periods"]["right"] == "chg_period" and items["checks.print"]["right"] == "print_checks"
    assert items["gl.void"]["right"] == "void" and items["dailylogs.delete"]["right"] == "delete"
    from backend.auth import PERMISSIONS
    assert set(items) == set(PERMISSIONS) - {"companies.manage"}       # every app permission is a securable item


def test_only_company_administrators_change_security(login):
    for role in ("pm", "bookkeeper", "superintendent", "field"):
        c = login(role)
        assert c.get("/v1/security").status_code == 403
        assert c.post("/v1/security/groups", json={"name": "X"}).status_code == 403


def test_read_only_group_can_open_but_not_save(login):
    owner, bk = login("owner"), login("bookkeeper")
    g = owner.post("/v1/security/groups", json={"name": "View Only"}).json()
    assert g["group_number"] == 7 and not any(g[r] for r in ("save", "delete", "void", "chg_period", "print_checks"))
    for key in ("gl.view", "gl.journal", "receipts.view_all", "jobs.view"):
        groups = [x["groups"] for x in owner.get("/v1/security").json()["items"] if x["key"] == key][0]
        assert owner.put(f"/v1/security/menu/{key}", json={"group_ids": groups + [g["id"]]}).status_code == 200
    assert owner.put(f"/v1/security/users/{_uid(bk)}/groups", json={"group_ids": [g["id"]]}).status_code == 200
    me = bk.get("/v1/auth/me").json()
    assert "gl.view" in me["permissions"] and "gl.journal" not in me["permissions"]      # Save = No
    assert bk.get("/v1/gl/trial-balance").status_code == 200
    assert bk.post("/v1/gl/journal", json={"lines": []}).status_code == 403
    assert bk.get("/v1/jobs/1/invoices").status_code == 403                                 # not permitted at all
    # back to the role default
    assert owner.put(f"/v1/security/users/{_uid(bk)}/groups", json={"group_ids": None}).json()["uses_role_default"]
    from backend.auth import ROLE_PERMISSIONS
    assert set(bk.get("/v1/auth/me").json()["permissions"]) == ROLE_PERMISSIONS["bookkeeper"]


def test_window_access_is_enforced_on_the_server(login):
    owner, pm = login("owner"), login("pm")
    g = _groups(owner)
    body = {"job_number": "P27-1", "name": "Security test", "project_type": "commercial"}
    assert owner.put("/v1/security/menu/jobs.manage", json={"group_ids": [g["owner"]["id"]]}).status_code == 200
    assert pm.post("/v1/jobs", json=body).status_code == 403
    assert owner.put("/v1/security/menu/jobs.manage", json={"group_ids": [g["owner"]["id"], g["pm"]["id"]]}).status_code == 200
    assert pm.post("/v1/jobs", json=body).status_code == 201


def test_no_group_ticked_means_every_group_sage_rule(login):
    owner, field = login("owner"), login("field")
    assert field.get("/v1/gl/trial-balance").status_code == 403
    r = owner.put("/v1/security/menu/gl.view", json={"group_ids": []}).json()
    assert r["everyone"] is True
    assert field.get("/v1/gl/trial-balance").status_code == 200


def test_rights_columns_gate_commands(login):
    owner, sup = login("owner"), login("superintendent")
    g = _groups(owner)
    assert "dailylogs.delete" in sup.get("/v1/auth/me").json()["permissions"]
    owner.patch(f"/v1/security/groups/{g['superintendent']['id']}", json={"delete": False})
    perms = sup.get("/v1/auth/me").json()["permissions"]
    assert "dailylogs.delete" not in perms and "dailylogs.write" in perms


def test_user_list_one_to_five_groups_and_union(login):
    owner, field = login("owner"), login("field")
    g = _groups(owner)
    uid = _uid(field)
    assert owner.put(f"/v1/security/users/{uid}/groups", json={"group_ids": []}).status_code == 422
    six = [owner.post("/v1/security/groups", json={"name": f"G{i}"}).json()["id"] for i in range(6)]
    assert owner.put(f"/v1/security/users/{uid}/groups", json={"group_ids": six}).status_code == 422
    assert owner.put(f"/v1/security/users/{uid}/groups", json={"group_ids": [g["field"]["id"], g["bookkeeper"]["id"]]}).status_code == 200
    perms = set(field.get("/v1/auth/me").json()["permissions"])
    assert {"gl.view", "dailylogs.write", "accounting.manage"} <= perms
    assert "security.manage" not in perms                                   # never for non-owners
    view = owner.get(f"/v1/security/users/{uid}").json()
    assert view["group_ids"] == [g["field"]["id"], g["bookkeeper"]["id"]] and any(a["area"] == "General Ledger" for a in view["areas"])


def test_owner_can_never_be_locked_out(login):
    owner = login("owner")
    g = owner.post("/v1/security/groups", json={"name": "Nothing"}).json()
    assert owner.put(f"/v1/security/users/{_uid(owner)}/groups", json={"group_ids": [g["id"]]}).status_code == 200
    perms = owner.get("/v1/auth/me").json()["permissions"]
    assert "users.manage" in perms and "security.manage" in perms
    assert owner.get("/v1/security").status_code == 200
    assert owner.put(f"/v1/security/users/{_uid(owner)}/groups", json={"group_ids": None}).status_code == 200


def test_role_change_resets_groups_and_default_groups_cannot_be_deleted(login):
    owner, field = login("owner"), login("field")
    g = _groups(owner)
    uid = _uid(field)
    owner.put(f"/v1/security/users/{uid}/groups", json={"group_ids": [g["bookkeeper"]["id"]]})
    assert owner.patch(f"/v1/auth/users/{uid}", json={"role": "superintendent"}).status_code == 200
    assert owner.get(f"/v1/security/users/{uid}").json()["uses_role_default"] is True
    assert owner.delete(f"/v1/security/groups/{g['pm']['id']}").status_code == 422
    extra = owner.post("/v1/security/groups", json={"name": "Temp"}).json()
    assert owner.delete(f"/v1/security/groups/{extra['id']}").status_code == 200


def test_subcontractor_logins_never_get_internal_screens(seeded):
    from backend import auth
    from backend.database import SessionLocal
    from backend.services import security
    with SessionLocal() as s:
        cid = s.query(m.Company).first().id
        u = auth.create_user(s, cid, username="sub2@x.local", password="Sub-Portal-2026", role="subcontractor")
        groups = security.ensure_security(s, cid)
        u.security_group_ids = [groups["owner"].id]
        s.flush()
        assert auth.principal_for_user(u).permissions <= {"subportal.use", "chat.use"}
        s.rollback()


def test_ap_ar_split_on_existing_accounting_routes(login):
    owner, pm = login("owner"), login("pm")
    g = _groups(owner)
    assert pm.get("/v1/jobs/1/invoices").status_code == 200 and pm.get("/v1/jobs/1/commitments").status_code == 200
    owner.put("/v1/security/menu/ar.view", json={"group_ids": [g["owner"]["id"], g["bookkeeper"]["id"]]})
    assert pm.get("/v1/jobs/1/invoices").status_code == 403
    assert pm.get("/v1/jobs/1/commitments").status_code == 200


def test_every_v1_route_checks_a_permission():
    """Every API route under /v1 depends on a permission check, except the short list that is open to any signed-in
    login on purpose (or checks inside the handler, listed here so a new unchecked route fails this test)."""
    from fastapi.routing import APIRoute
    from backend.api.main import app

    def checks(dep):
        for d in dep.dependencies:
            name = getattr(d.call, "__name__", "")
            if name in ("_check", "_company_admin") or checks(d):
                return True
        return False
    open_ok = re.compile(r"^/v1/(auth/(config|login|logout|me|invite-info|accept-invite)|companies|company|cost-codes|tax/|csi/|"
                         r"jobs$|jobs/\{job_id\}$|overview|crew|employees$|receipts|timesheets|pending|timeclock|change-orders|"
                         r"subcontracts|draws|ai/|subportal|sub-docs|chat|exports|audit|jobs/\{job_id\}/(costing|drilldown|contract|budget-lines)|"
                         r"approvals|integrations/jobtread|budget-lines|estimates|time-|labor|compliance|lien|aia|aging|cash-flow|"
                         r"daily-logs|schedule|rfis|submittals|punch|plans|jobs/\{job_id\}/(daily|schedule|rfis|submittals|punch|plans|weekly|"
                         r"aia|lien|compliance|photos))")
    missing = []
    for r in app.routes:
        if isinstance(r, APIRoute) and r.path.startswith("/v1/") and not checks(r.dependant) and not open_ok.match(r.path):
            missing.append(f"{sorted(r.methods)} {r.path}")
    assert not missing, missing
    # and every NEW Phase 27 route is permission-checked
    for r in app.routes:
        if isinstance(r, APIRoute) and r.path.startswith(("/v1/gl", "/v1/security")):
            assert checks(r.dependant), r.path


# ----------------------------------------------------------------------------- general ledger
def test_seeded_chart_of_accounts_sage_ranges(login):
    d = login("owner").get("/v1/gl/accounts").json()
    rng = {r["account_type"]: (r["low"], r["high"]) for r in d["ranges"]}
    assert rng["cash"] == (1000, 1099) and rng["direct_expense"] == (5000, 5999) and rng["overhead_expense"] == (7000, 7999)
    assert rng["admin_expense"] == (8000, 8999)
    acc = {a["number"]: a for a in d["accounts"]}
    for n, name in ((1000, "General Checking"), (1002, "Payroll Checking"), (1011, "Petty Cash"), (1020, "Savings")):
        assert acc[n]["short_name"] == name                                   # Sage user guide cash examples
    assert [acc[n]["cost_type"] for n in (5100, 5200, 5300, 5400, 5500)] == [1, 2, 3, 4, 5]
    assert acc[1110]["dedicated"] and acc[2000]["dedicated"] and acc[1110]["subsidiary"] == "job"
    assert {c["name"] for c in d["cost_types"]} == {"Material", "Labor", "Equipment", "Subcontract", "Other"}
    for a in d["accounts"]:
        lo, hi = rng[a["account_type"]]
        assert lo <= a["number"] <= hi


def test_auto_posting_balances_and_matches_the_subledgers(login):
    c = login("owner")
    tb = c.get("/v1/gl/trial-balance").json()
    assert tb["in_balance"] and tb["total_debit"] > 0
    rows = {r["number"]: r for r in tb["rows"]}
    from backend.database import SessionLocal
    with SessionLocal() as s:
        labor = sum(Decimal(str(t.labor_cost)) for t in s.query(m.TimesheetEntry).filter_by(status="approved"))
        subs = sum(Decimal(str(d.gross_amount)) for d in s.query(m.SubcontractorDraw).filter(m.SubcontractorDraw.status.in_(("approved", "paid"))))
    assert Decimal(str(rows[5200]["debit"])) == labor
    assert Decimal(str(rows[5400]["debit"])) == subs
    n = c.get("/v1/gl/journal").json()["total"]
    c.get("/v1/gl/trial-balance")
    assert c.get("/v1/gl/journal").json()["total"] == n                     # idempotent


def test_changed_source_reverses_and_reposts_and_drills_down(login):
    c = login("owner")
    c.get("/v1/gl/trial-balance")
    from backend.database import SessionLocal
    with SessionLocal() as s:
        r = s.query(m.Receipt).filter_by(status="approved").first()
        rid, old = r.id, Decimal(str(r.amount))
        r.amount = old + Decimal("100.00")
        s.commit()
    assert c.post("/v1/gl/post").json() == {"auto_post": True, "posted": 1, "reversed": 1}
    rows = c.get("/v1/gl/journal", params={"q": f"#{rid}"}).json()["rows"]
    rev = [x for x in rows if x["reverses_entry_id"]]
    assert rev and any(x["status"] == "reversed" for x in rows)
    assert c.get("/v1/gl/trial-balance").json()["in_balance"]
    live = [x for x in rows if x["status"] == "posted" and not x["reverses_entry_id"] and x["source"] == "AP"][0]
    e = c.get(f"/v1/gl/journal/{live['id']}").json()
    assert e["drill"]["type"] == "receipt" and e["drill"]["id"] == rid
    assert c.get(f"/v1/jobs/{e['drill']['job_id']}/drilldown/record", params={"type": "receipt", "id": rid}).status_code == 200
    assert e["total_debit"] == e["total_credit"] == float(old + Decimal("100.00"))


def test_inquiry_ties_to_trial_balance(login):
    c = login("owner")
    tb = {r["number"]: r for r in c.get("/v1/gl/trial-balance").json()["rows"]}
    for num in (5100, 2000, 1000):
        if num not in tb:
            continue
        inq = c.get(f"/v1/gl/accounts/{num}/inquiry", params={"start": "2000-01-01" if num < 4000 else None}).json()
        assert inq["ending_balance"] == pytest.approx(tb[num]["balance"])
        assert inq["rows"] and all("entry_number" in r for r in inq["rows"])


def test_invoice_posts_ar_and_cash_receipt(login):
    c = login("owner")
    inv = c.post("/v1/jobs/1/invoices", json={"gross_amount": "10000", "retainage_pct": "10", "status": "sent",
                                               "issued_date": "2026-11-30"}).json()
    tb = {r["number"]: r for r in c.get("/v1/gl/trial-balance", params={"as_of": "2026-12-31"}).json()["rows"]}
    # v8.13.0: job 1 is commercial over $10K, so the contractor's tax part goes to 2200 (10,000 - 10,000 / 1.0362694)
    assert tb[1110]["debit"] == 10000.0 and tb[4000]["credit"] == 9650.0 and tb[2200]["credit"] == 350.0
    c.patch(f"/v1/invoices/{inv['id']}", json={"status": "paid", "paid_date": "2026-12-05"})
    tb = {r["number"]: r for r in c.get("/v1/gl/trial-balance", params={"as_of": "2026-12-31"}).json()["rows"]}
    assert tb[1110]["debit"] == 1000.0                                      # retention stays in AR, like Sage
    assert c.get("/v1/gl/journal", params={"source": "CR"}).json()["total"] == 1


def test_manual_journal_entry_rules_void_and_periods(login):
    c = login("owner")
    bad = {"entry_date": "2026-12-01", "description": "x", "lines": [{"account": 8200, "debit": "500"}, {"account": 1000, "credit": "400"}]}
    assert c.post("/v1/gl/journal", json=bad).status_code == 422                          # out of balance
    ar = {"entry_date": "2026-12-01", "description": "x", "lines": [{"account": 1110, "debit": "5"}, {"account": 1000, "credit": "5"}]}
    assert "dedicated" in c.post("/v1/gl/journal", json=ar).json()["detail"]
    dx = {"entry_date": "2026-12-01", "description": "x", "lines": [{"account": 5100, "debit": "5"}, {"account": 1000, "credit": "5"}]}
    assert "needs a job" in c.post("/v1/gl/journal", json=dx).json()["detail"]
    ok = {"entry_date": "2026-12-01", "description": "December rent", "lines": [{"account": 8200, "debit": "1500"},
                                                                                 {"account": 1000, "credit": "1500"}]}
    e = c.post("/v1/gl/journal", json=ok).json()
    assert e["source"] == "JE" and e["period"] == 12 and e["lines"][0]["account"] == 8200
    v = c.post(f"/v1/gl/journal/{e['id']}/void").json()
    assert v["reverses_entry_id"] == e["id"] and c.get(f"/v1/gl/journal/{e['id']}").json()["status"] == "void"
    assert c.post(f"/v1/gl/journal/{e['id']}/void").status_code == 422
    assert c.post("/v1/gl/periods", json={"fiscal_year": 2026, "period": 11, "closed": True}).status_code == 200
    nov = dict(ok, entry_date="2026-11-15")
    assert "closed" in c.post("/v1/gl/journal", json=nov).json()["detail"]
    c.post("/v1/gl/periods", json={"fiscal_year": 2026, "period": 11, "closed": False})
    assert c.post("/v1/gl/journal", json=nov).status_code == 201
    sb = dict(ok, starting_balance=True, lines=[{"account": 1020, "debit": "2500"}, {"account": 3000, "credit": "2500"}])
    assert c.post("/v1/gl/journal", json=sb).json()["period"] == 0


def test_account_numbers_follow_ranges_and_lock_after_posting(login):
    c = login("owner")
    assert c.post("/v1/gl/accounts", json={"number": "8250", "short_name": "Yard Rent"}).json()["account_type"] == "admin_expense"
    assert c.post("/v1/gl/accounts", json={"number": "82.5", "short_name": "x"}).status_code == 422
    assert c.post("/v1/gl/accounts", json={"number": "5150", "short_name": "Lumber"}).status_code == 422      # needs a cost type
    assert c.post("/v1/gl/accounts", json={"number": "5150", "short_name": "Lumber", "cost_type": 1}).status_code == 201
    c.get("/v1/gl/accounts")
    assert "locked" in c.patch("/v1/gl/accounts/5200", json={"number": 5210}).json()["detail"]
    assert c.patch("/v1/gl/accounts/8250", json={"number": 8260}).json()["number"] == 8260
    assert c.patch("/v1/gl/setup", json={"ranges": [{"account_type": "cash", "low": 1000, "high": 1050}]}).status_code == 422


def test_gl_permissions_and_source_security(login):
    owner, pm, bk = login("owner"), login("pm"), login("bookkeeper")
    assert pm.get("/v1/gl/trial-balance").status_code == 403 and pm.post("/v1/gl/post").status_code == 403
    assert bk.get("/v1/gl/trial-balance").status_code == 200
    g = _groups(owner)
    owner.patch(f"/v1/security/groups/{g['bookkeeper']['id']}", json={"gl_sources": ["SC"]})
    rows = bk.get("/v1/gl/journal").json()["rows"]
    assert rows and {r["source"] for r in rows} == {"SC"}
    pr = [r for r in owner.get("/v1/gl/journal", params={"source": "PR"}).json()["rows"]][0]
    assert bk.get(f"/v1/gl/journal/{pr['id']}").status_code == 404
    assert owner.patch(f"/v1/security/groups/{g['bookkeeper']['id']}", json={"gl_sources": ["XX"]}).status_code == 422


def test_quickbooks_sync_is_still_wired():
    src = (ROOT / "backend" / "services" / "accounting.py").read_text()
    assert "qbo_sync.queue_auto_sync" in src
    gl = (ROOT / "backend" / "services" / "gl.py").read_text()
    assert "qbo" not in gl.lower().replace("quickbooks sync untouched", "")


def test_ms_contractors_tax_rule_unchanged():
    from backend.services.tax import MS_CONTRACTORS_TAX_MULTIPLIER, calculate_ms_contractors_tax
    assert MS_CONTRACTORS_TAX_MULTIPLIER == Decimal("1.0362694")
    assert not calculate_ms_contractors_tax(10000, "commercial").taxable
    assert calculate_ms_contractors_tax(10000.01, "commercial").taxable and not calculate_ms_contractors_tax(50000, "residential").taxable


# ----------------------------------------------------------------------------- migrations, UI, Spanish, version
def test_startup_migration_adds_security_column_to_existing_databases():
    from backend.database import migration_statements
    sql = migration_statements("postgresql", {"user_accounts": {"id", "username", "role"}})
    assert any("security_group_ids" in x and "IF NOT EXISTS" in x for x in sql)
    sql = migration_statements("sqlite", {"user_accounts": {"id", "security_group_ids", "clock_pin_hash", "jobtread_user_id"}})
    assert not any("security_group_ids" in x for x in sql)


def test_ui_wiring_desktop_and_phone():
    html = (FRONTEND / "index.html").read_text()
    for sub in ("gl-coa", "gl-tb", "gl-inq", "gl-je"):
        assert f'data-acct-sub="{sub}" data-perm="gl.view"' in html and f'data-acct-pane="{sub}"' in html
    assert 'data-tab="accounting" data-perm="accounting.manage|gl.view"' in html
    assert 'id="secPanel"' in html and 'data-perm="security.manage"' in html
    assert html.index("/accounting.js") < html.index("/gl.js") < html.index("/security.js")
    css = (FRONTEND / "gl.css").read_text()
    assert "@media (max-width:760px)" in css


def test_spanish_for_every_new_string():
    src = (FRONTEND / "i18n_dict.js").read_text(encoding="utf-8")
    ph = {k.lower() for k in re.findall(r'^"((?:[^"\\]|\\.)*)":', src, re.M)}
    want = set()
    for f in ("gl.js", "security.js"):
        want |= set(re.findall(r'L\("((?:[^"\\]|\\.)*)"\)', (FRONTEND / f).read_text()))
    from backend.services import gl, security
    for a, _k, lbl, _r in security.ITEMS:
        want |= {a, lbl}
    want |= set(security.GL_SOURCES.values()) | set(gl.TYPE_LABELS.values()) | {v[0] for v in gl.POSTING_KEYS.values()}
    want -= {"Material", "No"}                               # same word in Spanish
    missing = sorted(w for w in want if w.lower() not in ph)
    assert not missing, missing


def test_version_is_8_11_0(app_):
    from backend import __version__
    assert __version__ == "8.46.0"
    with TestClient(app_) as c:
        assert c.get("/health").json()["version"] == "8.46.0"
    assert 'version = "8.46.0"' in (ROOT / "pyproject.toml").read_text()
    sw = (FRONTEND / "sw.js").read_text()
    assert 'const VERSION = "co-shell-v8.46.0"' in sw and '"/gl.js"' in sw and '"/security.js"' in sw and '"/gl.css"' in sw
