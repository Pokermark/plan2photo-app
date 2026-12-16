"""Phase 24 (v8.8.0): Estimating is a first-class top-level tab next to Plan Room (moved out of Accounting).
Covers nav placement, one-source-of-truth relocation, role visibility (frontend perms) and backend route permissions
(superintendents get Estimating but never Accounting / QuickBooks), plus the unchanged MS contractor's tax math."""
import re
from pathlib import Path

from tests.test_phase17_estimating import _est, _get, _line
from tests.test_qbo_sync import login  # noqa: F401  (pytest fixture)

ROOT = Path(__file__).resolve().parent.parent
FRONTEND = ROOT / "frontend"
HTML = (FRONTEND / "index.html").read_text()


def _section(html: str, tab_id: str) -> str:
    start = html.index(f'<section id="{tab_id}"')
    return html[start:html.index("</section>", start)]


# ----------------------------------------------------------------------------- navigation / layout
def test_estimating_tab_is_right_after_plan_room_in_nav():
    nav = re.findall(r'<button data-tab="([a-z]+)"(?: class="active")?(?: data-perm="([^"]*)")?', HTML)
    order = [t for t, _ in nav]
    assert order.index("estimating") == order.index("plans") + 1
    assert dict(nav)["estimating"] == "estimates.manage"
    assert dict(nav)["accounting"] == "accounting.manage|gl.view"   # stricter accounting permission (v8.11.0: or GL view)
    assert "Estimating</button>" in HTML


def test_estimates_moved_out_of_accounting_single_source_of_truth():
    acct = _section(HTML, "tab-accounting")
    est = _section(HTML, "tab-estimating")
    for needle in ('data-acct-sub="estimates"', 'data-acct-pane="estimates"', "estList", "estImpForm", "Estimates &amp; Proposals",
                   "Import Estimate", "estNew", "estImpPanel"):
        assert needle not in acct, needle
    for needle in ('id="estList"', 'id="estListPanel"', 'id="estWork"', 'id="estHdrForm"', 'id="estLines"', 'id="estNew"', 'id="estPdf"',
                   'id="estConvert"', 'id="estImpPanel"', 'id="estImpForm"', 'id="estImpFile"', 'id="estImpTplCsv"', 'id="estImpTplJson"',
                   'id="estImpResult"', 'data-est-sub="estimates"', 'data-est-sub="import"', 'data-est-pane="estimates"', 'data-est-pane="import"',
                   "CSV / JSON / DXF", 'name="ms_tax_enabled"', "3.62694%", 'data-ctype="commercial"', 'data-ctype="residential"'):
        assert needle in est, needle
    assert HTML.index('id="tab-plans"') < HTML.index('id="tab-estimating"') < HTML.index('id="tab-cos"')
    assert 'id="estLineDlg"' in HTML                                  # the CSI line dialog still exists (once)
    ids = re.findall(r'\sid="([^"]+)"', HTML)
    assert len(ids) == len(set(ids))


def test_estimating_js_targets_new_tab_not_accounting():
    js = (FRONTEND / "estimating.js").read_text()
    assert 'PERM = "estimates.manage"' in js
    assert 'dataset.tab === "estimating"' in js and 'ev.detail === "estimating"' in js
    assert "data-acct-sub" not in js and "acctSub" not in js
    assert '"estimates.convert"' in js and '"estimates.import"' in js
    acct_js = (FRONTEND / "accounting.js").read_text()
    assert "CoEstimating" not in acct_js and "estList" not in acct_js and "estImp" not in acct_js
    assert 'estimating.js' in (FRONTEND / "sw.js").read_text()


# ----------------------------------------------------------------------------- permissions
def test_estimating_permission_matrix():
    from backend import auth
    for perm in ("estimates.manage", "estimates.convert", "estimates.import"):
        assert perm in auth.PERMISSIONS
    for role in ("owner", "pm", "superintendent", "bookkeeper"):
        assert "estimates.manage" in auth.ROLE_PERMISSIONS[role], role
        assert "estimates.import" in auth.ROLE_PERMISSIONS[role], role
    for role in ("owner", "pm", "bookkeeper"):
        assert "estimates.convert" in auth.ROLE_PERMISSIONS[role], role
    for role in ("field", "subcontractor"):
        for perm in ("estimates.manage", "estimates.convert", "estimates.import"):
            assert perm not in auth.ROLE_PERMISSIONS[role], (role, perm)
    assert "estimates.convert" not in auth.ROLE_PERMISSIONS["superintendent"]
    # Accounting / QuickBooks are NOT exposed to superintendents by this change
    for perm in ("accounting.manage", "quickbooks.manage"):
        assert perm not in auth.ROLE_PERMISSIONS["superintendent"], perm
    assert "accounting.manage" in auth.ROLE_PERMISSIONS["bookkeeper"] and "accounting.manage" in auth.ROLE_PERMISSIONS["pm"]


def test_estimating_routes_by_role_and_accounting_stays_closed_to_superintendent(login, seeded):
    owner = login("owner")
    eid = _est(owner)["id"]
    for role in ("owner", "pm", "superintendent", "bookkeeper"):
        c = login(role)
        assert c.get("/v1/estimates").status_code == 200, role
        assert c.get(f"/v1/estimates/{eid}").status_code == 200, role
        assert c.get(f"/v1/estimates/{eid}/proposal.pdf").status_code == 200, role
        assert c.get("/v1/accounting/estimates/import-template").status_code == 200, role
        mine = c.post("/v1/estimates", json={"title": f"{role} bid", "contract_type": "commercial"})
        assert mine.status_code == 201, role
        assert c.post(f"/v1/estimates/{mine.json()['id']}/lines", json={"csi_division": "03", "description": "x", "unit_cost": 5}).status_code == 201
        assert c.post("/v1/accounting/estimates/import", json=[{"csi_division": "03", "description": "x"}]).status_code == 201, role
    # convert-to-job (creates a live job contract) stays owner / PM / bookkeeper
    sup = login("superintendent")
    assert sup.post(f"/v1/estimates/{eid}/convert-to-job").status_code == 403
    for role in ("owner", "pm", "bookkeeper"):
        e2 = _est(owner)["id"]
        _line(owner, e2)
        assert login(role).post(f"/v1/estimates/{e2}/convert-to-job").status_code == 200, role
    # field: nothing
    f = login("field")
    assert f.get("/v1/estimates").status_code == 403
    assert f.post("/v1/estimates", json={"title": "x"}).status_code == 403
    assert f.get("/v1/accounting/estimates/import-template").status_code == 403
    # superintendent still cannot touch Accounting or QuickBooks
    for path in ("/v1/accounting/wip", "/v1/jobs/1/accounting/ledger", "/v1/jobs/1/subcodes", "/v1/jobs/1/commitments",
                 "/v1/integrations/quickbooks/status"):
        assert sup.get(path).status_code == 403, path
    # bookkeeper keeps Accounting + QuickBooks
    bk = login("bookkeeper")
    assert bk.get("/v1/accounting/wip").status_code == 200
    assert bk.get("/v1/integrations/quickbooks/status").status_code == 200


def test_me_permissions_drive_tab_visibility(login, seeded):
    seen = {}
    for role in ("owner", "pm", "superintendent", "bookkeeper", "field"):
        me = login(role).get("/v1/auth/me").json()
        perms = set(me.get("permissions") or [])
        seen[role] = ("estimates.manage" in perms, "accounting.manage" in perms)
    assert seen == {"owner": (True, True), "pm": (True, True), "bookkeeper": (True, True),
                    "superintendent": (True, False), "field": (False, False)}


# ----------------------------------------------------------------------------- features unchanged
def test_ms_contractors_tax_unchanged_after_move(login, seeded):
    c = login("superintendent")           # the new Estimating audience still gets the exact 1.0362694 math
    def priced(amount, ctype="commercial"):
        e = _est(c, title=f"{ctype} {amount}", contract_type=ctype, overhead_pct=0, profit_pct=0)
        _line(c, e["id"], description="Lump", unit="LS", quantity=1, unit_cost=None, line_cost=amount)
        return _get(c, e["id"])["pricing"]
    big = priced(250000)
    assert big["ms_tax_applies"] is True and big["ms_contractor_tax"] == 9067.35 and big["grand_total"] == 259067.35
    assert priced(10000)["ms_contractor_tax"] == 0.0                     # $10,000 or less: no tax
    assert priced(250000, "residential")["ms_contractor_tax"] == 0.0     # residential: never


def test_estimate_import_templates_and_csv_still_work_for_bookkeeper(login, seeded):
    bk = login("bookkeeper")
    assert bk.get("/v1/accounting/estimates/import-template", params={"fmt": "csv"}).status_code == 200
    assert bk.get("/v1/accounting/estimates/import-template", params={"fmt": "json"}).status_code == 200
    csv = b"csi_division,description,quantity,unit,unit_cost\n03,Footings,10,CY,100\n"
    r = bk.post("/v1/accounting/estimates/import", files={"file": ("t.csv", csv, "text/csv")})
    assert r.status_code == 201 and r.json()["imported_count"] == 1
