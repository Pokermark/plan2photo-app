"""Phase 26 (v8.10.0): interactive report drill-down.

Every drillable number lists the records that make it up (they must SUM to the number), each record opens its detail and source
document through the existing authenticated file routes, permissions follow the role, and the Spanish dictionary covers every
new string (keyed en/es contract + the English labels the server sends)."""
import ast
import io
import json
import re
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
PNG = (b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\rIDATx\x9cc\xf8\xff\xff?"
       b"\x00\x05\xfe\x02\xfe\xa7\x9a\xa0\xa0\x00\x00\x00\x00IEND\xaeB\x60\x82")
PDF = b"%PDF-1.4\n%test\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n"
COSTING_METRICS = ("budget", "materials", "labor", "subs", "actual", "variance", "committed", "projected")
LEDGER_METRICS = ("l_budget", "l_committed", "l_actual", "l_pending", "l_remaining")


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


def jobs(c):
    return c.get("/v1/jobs").json()


def dd(c, jid, metric, code=None):
    return c.get(f"/v1/jobs/{jid}/drilldown", params={"metric": metric, **({"csi_code": code} if code else {})})


def cents(x):
    return Decimal(str(x)).quantize(Decimal("0.01"))


# ============================================================================= the rows add up to the cell
def test_every_costing_cell_sums_to_the_table_value(login):
    o = login("owner")
    checked = 0
    for j in jobs(o):
        cost = o.get(f"/v1/jobs/{j['id']}/costing").json()
        s = cost["summary"]
        expected_total = {"budget": s["budget"], "materials": s["actual_materials"]["total"], "labor": s["actual_labor"]["total"],
                          "subs": s["actual_subs"]["total"], "actual": s["total_actual"], "variance": s["variance"],
                          "committed": s["sub_committed"], "projected": s["projected_cost"]}
        for metric in COSTING_METRICS:
            d = dd(o, j["id"], metric).json()
            assert d["reconciled"], (j["job_number"], metric, d["total"], d["cell_value"])
            assert cents(sum(cents(r["amount"]) for r in d["rows"])) == cents(expected_total[metric]), (j["job_number"], metric)
            assert cents(d["total"]) == cents(expected_total[metric])
            checked += 1
        for div in cost["divisions"]:
            exp = {"budget": div["budget"], "materials": div["actual_materials"]["total"], "labor": div["actual_labor"]["total"],
                   "subs": div["actual_subs"]["total"], "actual": div["total_actual"], "variance": div["variance"],
                   "committed": div["sub_committed"], "projected": div["projected_cost"]}
            for metric in COSTING_METRICS:
                d = dd(o, j["id"], metric, div["csi_code"]).json()
                assert cents(sum(cents(r["amount"]) for r in d["rows"])) == cents(exp[metric]), (j["job_number"], div["csi_code"], metric)
                assert d["reconciled"] and d["csi_code"] == div["csi_code"]
                assert all(r["csi_code"] == div["csi_code"] for r in d["rows"])
                checked += 1
        pend = dd(o, j["id"], "pending").json()
        assert pend["count"] == s["pending_approvals"]["total"] and pend["reconciled"]
    assert checked > 100


def test_ledger_wip_and_contract_cells_sum(login):
    o = login("owner")
    for j in jobs(o):
        led = o.get(f"/v1/jobs/{j['id']}/accounting/ledger").json()
        wip = o.get(f"/v1/jobs/{j['id']}/accounting/wip").json()
        S = led["summary"]
        exp = {"l_budget": S["revised_budget"], "l_committed": S["committed"], "l_actual": S["actual"], "l_pending": S["pending"],
               "l_remaining": S["remaining_budget"], "billed": wip["billed_to_date"], "collected": wip["collected_to_date"],
               "retainage_receivable": wip["retainage_receivable"], "contract_pretax": wip["revised_contract"],
               "contract_original": wip["original_contract"], "contract_cos": wip["approved_change_orders"]}
        for metric, v in exp.items():
            d = dd(o, j["id"], metric).json()
            assert d["reconciled"], (metric, d["total"], v)
            assert cents(d["total"]) == cents(v), (j["job_number"], metric)
        for div in led["divisions"]:
            for metric, key in (("l_budget", "revised_budget"), ("l_committed", "committed"), ("l_actual", "actual"),
                                ("l_pending", "pending"), ("l_remaining", "remaining")):
                d = dd(o, j["id"], metric, div["csi_code"]).json()
                assert cents(d["total"]) == cents(div[key]), (j["job_number"], div["csi_code"], metric)
        job = o.get(f"/v1/jobs/{j['id']}").json()
        d = dd(o, j["id"], "contract").json()
        assert d["reconciled"] and cents(d["total"]) == cents(job["revised_total_contract"])
        kinds = [r["type"] for r in d["rows"]]
        assert kinds[0] == "contract_original" and kinds[-1] == "tax"


def test_mississippi_tax_row_follows_the_existing_rule(login):
    o = login("owner")
    com, res = [j for j in jobs(o) if j["project_type"] == "commercial"][0], [j for j in jobs(o) if j["project_type"] == "residential"][0]
    d = dd(o, com["id"], "contract").json()
    tax = [r for r in d["rows"] if r["type"] == "tax"][0]
    pre = sum(cents(r["amount"]) for r in d["rows"] if r["type"] != "tax")
    assert abs(cents(tax["amount"]) - pre * Decimal("0.0362694")) <= Decimal("0.01")      # the existing x1.0362694 rule
    d2 = dd(o, res["id"], "contract").json()
    assert cents([r for r in d2["rows"] if r["type"] == "tax"][0]["amount"]) == 0


def test_flagged_items_are_listed_separately_and_never_counted(login):
    o = login("owner")
    found = False
    for j in jobs(o):
        for metric in ("materials", "actual"):
            d = dd(o, j["id"], metric).json()
            for r in d["excluded"]:
                found = True
                assert r["status"] == "flagged"
                assert r["id"] not in [x["id"] for x in d["rows"] if x["type"] == r["type"]]
            assert cents(d["total"]) == cents(d["cell_value"])
    assert found, "the sample data has a flagged receipt"


def test_rows_carry_date_person_description_amount_status(login):
    o = login("owner")
    j = jobs(o)[0]
    d = dd(o, j["id"], "actual").json()
    assert d["count"] > 20
    for r in d["rows"]:
        assert {"type", "id", "label", "date", "who", "description", "amount", "status", "has_file"} <= set(r)
        assert r["who"] and r["status"] and r["date"]
    assert {r["type"] for r in d["rows"]} == {"receipt", "timesheet", "draw"}
    assert [g for g in dict.fromkeys(r["group"] for r in d["rows"])] == ["Materials (receipts and invoices)", "Labor (timesheets)", "Subcontractor draws"]


def test_variance_is_budget_minus_actual_in_signed_rows(login):
    o = login("owner")
    j = jobs(o)[0]
    d = dd(o, j["id"], "variance", "03").json()
    assert d["reconciled"]
    assert all(r["amount"] > 0 for r in d["rows"] if r["type"] == "budget_line")
    assert all(r["amount"] < 0 for r in d["rows"] if r["type"] != "budget_line")


def test_projected_adds_unbilled_commitments(login):
    o = login("owner")
    j = jobs(o)[0]
    d = dd(o, j["id"], "projected").json()
    unb = [r for r in d["rows"] if r["type"] == "unbilled"]
    assert unb and d["reconciled"]
    rec = o.get(f"/v1/jobs/{j['id']}/drilldown/record", params={"type": "unbilled", "id": unb[0]["id"]}).json()
    assert rec["related"] and rec["no_attachment"]


# ============================================================================= level 2: detail + source documents
def _receipt_with_file(o, job_id, code="03"):
    r = o.post("/v1/receipts", data={"job_id": job_id, "vendor": "Gulf Lumber Co", "amount": "123.45", "receipt_date": "2026-12-01",
                                      "csi_code": code, "description": "Drilldown test receipt", "submitted_by": "Test"},
               files={"file": ("receipt.png", io.BytesIO(PNG), "image/png")})
    assert r.status_code == 201, r.text
    return r.json()


def test_receipt_detail_links_the_stored_file_and_it_downloads(login):
    o = login("owner")
    j = jobs(o)[0]
    rc = _receipt_with_file(o, j["id"])
    d = dd(o, j["id"], "materials", "03").json()
    row = [r for r in d["rows"] if r["id"] == rc["id"] and r["type"] == "receipt"][0]
    assert row["has_file"] is True and d["reconciled"]
    rec = o.get(f"/v1/jobs/{j['id']}/drilldown/record", params={"type": "receipt", "id": rc["id"]}).json()
    assert [f for f in rec["fields"] if f["label"] == "Vendor"][0]["value"] == "Gulf Lumber Co"
    att = rec["attachments"]
    assert len(att) == 1 and att[0]["url"] == f"/v1/receipts/{rc['id']}/file" and att[0]["mime"] == "image/png"
    f = o.get(att[0]["url"])
    assert f.status_code == 200 and f.content == PNG
    assert not rec["no_attachment"]


def test_a_record_without_a_file_says_so_plainly(login):
    o = login("owner")
    j = jobs(o)[0]
    d = dd(o, j["id"], "materials").json()
    plain = [r for r in d["rows"] if not r["has_file"]][0]
    rec = o.get(f"/v1/jobs/{j['id']}/drilldown/record", params={"type": plain["type"], "id": plain["id"]}).json()
    assert rec["attachments"] == [] and "No receipt photo" in rec["no_attachment"]
    ts = [r for r in dd(o, j["id"], "labor").json()["rows"]][0]
    rec = o.get(f"/v1/jobs/{j['id']}/drilldown/record", params={"type": "timesheet", "id": ts["id"]}).json()
    assert rec["attachments"] == [] and "no source document" in rec["no_attachment"].lower()
    bl = dd(o, j["id"], "budget").json()["rows"][0]
    rec = o.get(f"/v1/jobs/{j['id']}/drilldown/record", params={"type": "budget_line", "id": bl["id"]}).json()
    assert rec["no_attachment"] and rec["attachments"] == []


def test_every_listed_record_opens(login):
    o = login("owner")
    n = 0
    for j in jobs(o):
        for metric in ("actual", "committed", "budget", "l_committed", "l_actual", "contract"):
            for r in dd(o, j["id"], metric).json()["rows"]:
                if r["type"] == "unbilled":
                    continue
                resp = o.get(f"/v1/jobs/{j['id']}/drilldown/record", params={"type": r["type"], "id": r["id"]})
                assert resp.status_code == 200, (metric, r, resp.text)
                body = resp.json()
                assert body["title"] and body["fields"] and ("attachments" in body)
                n += 1
    assert n > 100


def test_sub_documents_are_offered_as_related_uploads_not_proof(login, app_):
    o = login("owner")
    j = jobs(o)[0]
    sub = [s for s in o.get(f"/v1/subcontracts?job_id={j['id']}").json()][0]
    inv = o.post("/v1/auth/invites", json={"email": "gulfmech@sub.example", "display_name": "Gulf Mech", "role": "subcontractor",
                                           "job_ids": [j["id"]], "vendor_name": sub["subcontractor_name"]})
    assert inv.status_code == 201, inv.text
    token = inv.json()["invite_path"].split("invite=", 1)[1]
    sc = TestClient(app_)
    sc.__enter__()
    try:
        assert sc.post("/v1/auth/accept-invite", json={"token": token, "password": "Sub-Password-2026"}).status_code == 200
        up = sc.post(f"/v1/subportal/jobs/{j['id']}/docs", data={"doc_type": "invoice", "title": "Pay App 2"},
                     files={"file": ("payapp2.pdf", io.BytesIO(PDF), "application/pdf")})
        assert up.status_code == 201, up.text
        doc_id = up.json()["id"]
        rec = o.get(f"/v1/jobs/{j['id']}/drilldown/record", params={"type": "subcontract", "id": sub["id"]}).json()
        assert [a["url"] for a in rec["attachments"]] == [f"/v1/sub-docs/{doc_id}/file"]
        assert rec["attachments"][0]["relation"] == "related" and rec["attachment_note"]
        assert o.get(rec["attachments"][0]["url"]).content == PDF
        assert any(r["related_file"] for r in dd(o, j["id"], "committed").json()["rows"])
        # the sub itself can never open the drill-down
        assert dd(sc, j["id"], "actual").status_code == 403
        assert sc.get(f"/v1/jobs/{j['id']}/drilldown/record", params={"type": "subcontract", "id": sub["id"]}).status_code == 403
    finally:
        sc.__exit__(None, None, None)


def test_record_from_another_job_or_company_is_not_found(login):
    o = login("owner")
    j1, j2 = jobs(o)[:2]
    r2 = dd(o, j2["id"], "materials").json()["rows"][0]
    assert o.get(f"/v1/jobs/{j1['id']}/drilldown/record", params={"type": "receipt", "id": r2["id"]}).status_code == 404
    assert o.get(f"/v1/jobs/{j1['id']}/drilldown/record", params={"type": "receipt", "id": 999999}).status_code == 404
    assert o.get(f"/v1/jobs/{j1['id']}/drilldown/record", params={"type": "nonsense", "id": 1}).status_code == 422
    assert dd(o, 999999, "budget").status_code == 404
    assert dd(o, j1["id"], "nonsense").status_code == 422
    assert dd(o, j1["id"], "budget", "3x").status_code == 422


# ============================================================================= permissions
def test_permissions_follow_the_role(login):
    o, pm, bk, sup, fld = login("owner"), login("pm"), login("bookkeeper"), login("superintendent"), login("field")
    jid = jobs(o)[0]["id"]
    for c in (o, pm, bk):                                           # costing.full + every record permission
        for metric in COSTING_METRICS + LEDGER_METRICS + ("contract", "billed", "pending"):
            assert dd(c, jid, metric).status_code == 200, metric
    # superintendent: costing.budget - budget, materials, subs & commitments only; no labor $, contract or accounting numbers
    for metric in ("budget", "materials", "subs", "committed"):
        assert dd(sup, jid, metric).status_code == 200, metric
    for metric in ("labor", "actual", "variance", "projected", "pending", "contract", "contract_cos") + LEDGER_METRICS + ("billed",):
        assert dd(sup, jid, metric).status_code == 403, metric
    # field crew: nothing
    for metric in COSTING_METRICS + LEDGER_METRICS + ("contract",):
        assert dd(fld, jid, metric).status_code == 403, metric
    some = dd(o, jid, "actual").json()["rows"]
    for r in some[:1]:
        assert fld.get(f"/v1/jobs/{jid}/drilldown/record", params={"type": r["type"], "id": r["id"]}).status_code == 403
    ts = [r for r in some if r["type"] == "timesheet"][0]
    assert sup.get(f"/v1/jobs/{jid}/drilldown/record", params={"type": "timesheet", "id": ts["id"]}).status_code == 403
    cost = [r for r in dd(o, jid, "l_actual").json()["rows"] if r["type"] == "cost_entry"]
    for r in cost[:1]:
        assert sup.get(f"/v1/jobs/{jid}/drilldown/record", params={"type": "cost_entry", "id": r["id"]}).status_code == 403
    co = dd(o, jid, "contract_cos").json()["rows"][0]
    assert sup.get(f"/v1/jobs/{jid}/drilldown/record", params={"type": "change_order", "id": co["id"]}).status_code == 403
    assert bk.get(f"/v1/jobs/{jid}/drilldown/record", params={"type": "change_order", "id": co["id"]}).status_code == 200


def test_requires_sign_in(app_):
    with TestClient(app_) as c:
        assert c.get("/v1/jobs/1/drilldown", params={"metric": "budget"}).status_code == 401
        assert c.get("/v1/jobs/1/drilldown/record", params={"type": "receipt", "id": 1}).status_code == 401


def test_superintendent_budget_line_hides_contract_values(login):
    o, sup = login("owner"), login("superintendent")
    jid = jobs(o)[0]["id"]
    co_lines = [r for r in dd(sup, jid, "budget").json()["rows"] if r["status"] == "change order"]
    assert co_lines
    rec = sup.get(f"/v1/jobs/{jid}/drilldown/record", params={"type": "budget_line", "id": co_lines[0]["id"]}).json()
    labels = [f["label"] for f in rec["fields"]]
    assert "Change order" in labels and "Contract change (pre-tax)" not in labels and not rec["related"]


# ============================================================================= frontend wiring + Spanish contract
def _dict():
    src = (FRONTEND / "i18n_dict.js").read_text(encoding="utf-8")
    prefix = "window.I18N_DICT = "
    return json.loads(src[src.index(prefix) + len(prefix):].strip()[:-1])


D = _dict()
HTML = (FRONTEND / "index.html").read_text(encoding="utf-8")
SW = (FRONTEND / "sw.js").read_text(encoding="utf-8")
DRILL_JS = (FRONTEND / "drilldown.js").read_text(encoding="utf-8")
APP_JS = (FRONTEND / "app.js").read_text(encoding="utf-8")
ACCT_JS = (FRONTEND / "accounting.js").read_text(encoding="utf-8")


def test_spanish_dictionary_covers_every_drilldown_key():
    used = set(re.findall(r"\bT\(\s*\"(drill\.[A-Za-z0-9_.]+)\"", DRILL_JS))
    assert len(used) > 25
    for k in used:
        assert k in D["en"] and D["es"].get(k, "").strip(), "missing en/es for " + k
    assert set(D["en"]) == set(D["es"])
    for k in D["en"]:
        if k.startswith("drill."):
            assert sorted(re.findall(r"\{(\w+)\}", D["en"][k])) == sorted(re.findall(r"\{(\w+)\}", D["es"][k])), k
    for status in ("approved", "pending", "flagged", "paid", "budget", "change order", "committed", "calculated", "contract", "active",
                   "closed", "completed", "open", "void", "draft", "sent", "submitted", "rejected"):
        assert "drill.st." + status in D["en"], status
    assert D["en"]["drill.close"] == "Close" and D["es"]["drill.close"] == "Cerrar"


def test_every_english_label_the_server_sends_has_a_spanish_phrase():
    tree = ast.parse((ROOT / "backend/services/drilldown.py").read_text(encoding="utf-8"))
    out = set()

    def const(n):
        return n.value if isinstance(n, ast.Constant) and isinstance(n.value, str) else None
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            fn = node.func.id if isinstance(node.func, ast.Name) else getattr(node.func, "attr", "")
            if fn == "_fld" and node.args and const(node.args[0]):
                out.add(const(node.args[0]))
            if fn in ("_row", "_ref") and len(node.args) > 2 and const(node.args[2]):
                out.add(const(node.args[2]))
            if fn == "append" and node.args and const(node.args[0]):
                out.add(const(node.args[0]))
        if isinstance(node, ast.Assign):
            t = node.targets[0]
            if isinstance(t, ast.Subscript) and const(t.slice) in ("no_attachment", "attachment_note") and const(node.value):
                out.add(const(node.value))
            if isinstance(t, ast.Name) and t.id in ("METRICS", "PART_GROUP", "SOURCE_LABEL") and isinstance(node.value, ast.Dict):
                for v in node.value.values:
                    if const(v):
                        out.add(const(v))
                    elif isinstance(v, ast.Tuple) and len(v.elts) > 1 and const(v.elts[1]):
                        out.add(const(v.elts[1]))
    ph = {k.lower() for k in D["phrases"]}
    same = {"JobTread", "Total"}          # spelled the same in Spanish (the dictionary drops identity entries)
    missing = sorted(s for s in out if s not in same and s.lower() not in ph and not any(re.match(p[0], s) for p in D["patterns"]))
    assert not missing, missing


def test_new_patterns_compile_and_translate():
    for src, flags, tpl in D["patterns"]:
        rx = re.compile(src)
        for g in re.findall(r"\{t?(\d)\}", tpl):
            assert int(g) <= rx.groups, (src, tpl)
    pats = {p[0]: p for p in D["patterns"]}
    for sample, es in (("Sub draw #3", "Giro de sub n.º 3"), ("Receipt - Home Depot", "Recibo - Home Depot"),
                       ("Draw #2 gross (retainage held 1,000.00)", "Giro n.º 2 bruto (retención 1,000.00)")):
        hit = [p for p in D["patterns"] if re.match(p[0], sample)]
        assert hit, sample
        g = re.match(hit[0][0], sample).groups()
        assert re.sub(r"\{t?(\d)\}", lambda mm: g[int(mm.group(1)) - 1], hit[0][2]) == es


def test_frontend_is_wired_for_drilldown():
    assert '<script src="/drilldown.js"></script>' in HTML and '<link rel="stylesheet" href="/drilldown.css">' in HTML
    assert "/drilldown.js" in SW and "/drilldown.css" in SW
    assert HTML.index('src="/app.js"') < HTML.index('src="/drilldown.js"')
    for metric in ("contract", "actual", "variance", "projected", "pending"):          # the five summary cards
        assert ', "' + metric + '"]' in APP_JS, metric
    for cell in ("budget", "materials", "labor", "subs", "actual", "variance"):
        assert APP_JS.count('ddAttrs("' + cell + '", d.csi_code)') >= 1 and APP_JS.count('ddAttrs("' + cell + '")') >= 1, cell
    for metric in ("l_budget", "l_committed", "l_actual", "l_remaining", "billed", "contract_pretax"):
        assert 'ddAttrs("' + metric in ACCT_JS, metric
    assert "data-dd-rec" in ACCT_JS
    css = (FRONTEND / "drilldown.css").read_text(encoding="utf-8")
    assert "underline dotted" in css and "@media (max-width:700px)" in css and "100dvh" in css, "clickable cue + phone sheet"
    for k in ("ddBackdrop", 'role=\'dialog\'', "aria-modal"):
        assert k in DRILL_JS
    assert "/v1/jobs/" in DRILL_JS and "/drilldown/record" in DRILL_JS
    assert "window.open" not in DRILL_JS and "http" not in re.sub(r"https?://www\.w3\.org", "", DRILL_JS).replace("http-equiv", ""), "files only through api()"


def test_version_is_8_10_0(login, app_):
    from backend import __version__
    assert __version__ == "8.68.0"
    with TestClient(app_) as c:
        assert c.get("/health").json()["version"] == "8.68.0"
    assert 'version = "8.68.0"' in (ROOT / "pyproject.toml").read_text()
    assert 'const VERSION = "co-shell-v8.68.0"' in SW
    for f in ("/drilldown.js", "/drilldown.css"):
        assert f in SW
