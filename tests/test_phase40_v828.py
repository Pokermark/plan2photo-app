"""v8.28.0: PO change-order log, bank fee / interest entries, payroll worksheets, budget alerts, the field daily log,
Ask AI across the program (confirm gate, double confirm for voids, no deletes, permissions, field-app allowlist, activity log,
Spanish cards, attachments, links), cost-code suggestions and the knowledge base (coverage + retrieval eval)."""
import io
import json
import re
from datetime import date
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from backend import models as m
from backend.services import ai_assistant as ai

ROOT = Path(__file__).resolve().parent.parent
PW = {"owner": ("owner@demo.local", "Demo-Owner-2026"), "pm": ("pm@demo.local", "Demo-PM-2026"),
      "bookkeeper": ("bookkeeper@demo.local", "Demo-Books-2026"), "field": ("field@demo.local", "Demo-Field-2026"),
      "superintendent": ("super@demo.local", "Demo-Super-2026")}


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    for k in ("XAI_API_KEY", "CONTRACTOR_OPS_AI_MAX_PER_HOUR"):
        monkeypatch.delenv(k, raising=False)
    ai._RATE.clear()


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
        r = c.post("/v1/auth/login", json={"username": u, "password": pw})
        assert r.status_code == 200, r.text
        return c
    yield _login
    for c in made:
        c.__exit__(None, None, None)


def db():
    from backend.database import SessionLocal
    return SessionLocal()


def principal(s, role, field_only=False):
    from backend import auth
    u = s.scalar(select(m.UserAccount).where(m.UserAccount.role == role))
    p = auth.principal_for_user(u)
    p.field_only = field_only
    return p


def active_job(s):
    return s.scalars(select(m.Job).where(m.Job.status == "active").order_by(m.Job.id)).first()


def _pdf_text(b: bytes) -> str:
    from pypdf import PdfReader
    return "\n".join(p.extract_text() or "" for p in PdfReader(io.BytesIO(b)).pages)


# ============================================================================= 1. PO change-order log
def test_po_change_order_lifecycle_lock_and_permissions(login):
    bk, ow = login("bookkeeper"), login("owner")
    with db() as s:
        jid = active_job(s).id
    c = bk.post(f"/v1/jobs/{jid}/commitments", json={"kind": "po", "vendor_name": "Coast Lumber", "csi_division": "06",
                                                     "original_amount": "10000", "approved_co_amount": "500", "status": "open"})
    assert c.status_code == 201, c.text
    cm = c.json()
    assert cm["co_log_count"] == 0 and cm["co_typed_before_log"] == 500
    r = bk.post(f"/v1/commitments/{cm['id']}/change-orders", json={"amount": "1200", "description": "Add trusses"})
    assert r.status_code == 201, r.text
    pco = r.json()
    assert pco["status"] == "pending" and pco["label"] == "PCO-001"
    assert bk.post(f"/v1/commitment-change-orders/{pco['id']}/approve").status_code == 403       # bookkeeper can't approve
    a = ow.post(f"/v1/commitment-change-orders/{pco['id']}/approve")
    assert a.status_code == 200 and a.json()["status"] == "approved"
    lst = bk.get(f"/v1/jobs/{jid}/commitments").json()
    row = next(x for x in lst if x["id"] == cm["id"])
    assert float(row["approved_co_amount"]) == 1700 and row["co_log_approved"] == 1200 and row["co_locked"]
    # typed edits are locked once a log exists; deleting is refused
    e = bk.patch(f"/v1/commitments/{cm['id']}", json={"approved_co_amount": "9999"})
    assert e.status_code in (400, 409, 422) and "change-order log" in e.text
    assert bk.delete(f"/v1/commitments/{cm['id']}").status_code in (400, 409, 422)
    v = ow.post(f"/v1/commitment-change-orders/{pco['id']}/void", json={"note": "wrong"})
    assert v.status_code == 200 and v.json()["status"] == "void"
    row = next(x for x in bk.get(f"/v1/jobs/{jid}/commitments").json() if x["id"] == cm["id"])
    assert float(row["approved_co_amount"]) == 500
    assert ow.get(f"/v1/commitment-change-orders?job_id={jid}").json()[0]["status"] == "void"


def test_new_tables_are_additive():
    from backend.database import Base
    for t in ("commitment_change_orders", "ai_action_log", "vendor_code_defaults"):
        assert t in Base.metadata.tables


# ============================================================================= 2. bank fee / interest entries
def test_bank_item_journal_entry_and_cleared_line(login):
    bk = login("bookkeeper")
    acc = bk.get("/v1/bankrec/item-accounts").json()
    assert acc["fee_default"] == 8900 and acc["interest_default"] == 9100
    nums = {a["number"] for a in acc["accounts"]}
    assert 8900 in nums and 9100 in nums and 1000 not in nums and 2000 not in nums and 1110 not in nums
    r = bk.post("/v1/bankrec/bank-item", json={"cash_account": 1000, "amount": "-15.00", "entry_date": date.today().isoformat(),
                                                "description": "MONTHLY SERVICE FEE", "gl_account": 8900})
    assert r.status_code == 201, r.text
    out = r.json()
    assert out["cash_line_id"] and out["gl_account"] == 8900
    st = bk.get("/v1/bankrec", params={"cash_account": 1000}).json()
    line = next(x for x in st["lines"] if x["line_id"] == out["cash_line_id"])
    assert float(line["payment"]) == 15.0
    sv = bk.post("/v1/bankrec", json={"cash_account": 1000, "statement_date": st["statement_date"], "statement_balance": "0",
                                      "cleared_line_ids": [out["cash_line_id"]]})
    assert sv.status_code == 200 and sv.json()["cleared_count"] == 1
    assert bk.post("/v1/bankrec/bank-item", json={"cash_account": 1000, "amount": "-5", "entry_date": date.today().isoformat(),
                                                  "gl_account": 2000}).status_code in (400, 422)
    fld = login("field")
    assert fld.post("/v1/bankrec/bank-item", json={"cash_account": 1000, "amount": "-5", "entry_date": "2026-12-01",
                                                   "gl_account": 8900}).status_code == 403


# ============================================================================= 3. payroll worksheets
def test_payroll_worksheet_pdfs_are_labelled_worksheets(login):
    bk = login("bookkeeper")
    for url in ("/v1/payroll/worksheets/941.pdf?year=2026&quarter=4", "/v1/payroll/worksheets/w2.pdf?year=2026",
                "/v1/payroll/worksheets/ms-89-140.pdf?year=2026"):
        r = bk.get(url)
        assert r.status_code == 200 and r.headers["content-type"].startswith("application/pdf"), url
        txt = _pdf_text(r.content).upper()
        assert "WORKSHEET" in txt and "NOT AN OFFICIAL FORM" in txt, url
    assert login("field").get("/v1/payroll/worksheets/941.pdf?year=2026&quarter=4").status_code == 403


# ============================================================================= 4. budget alerts
def test_budget_alerts_routes_and_report(login):
    ow = login("owner")
    with db() as s:
        jid = active_job(s).id
    r = ow.get(f"/v1/jobs/{jid}/budget-alerts")
    assert r.status_code == 200 and r.json()["thresholds"] == {"near": 90, "over": 100} or "thresholds" in r.json()
    allr = ow.get("/v1/budget-alerts").json()
    assert "alerts" in allr
    for al in allr["alerts"]:
        assert al["level"] in ("near", "over") and (al["percent"] is None or al["percent"] >= 90)
    rep = ow.get("/v1/reports/budget-alerts")
    assert rep.status_code == 200, rep.text
    assert login("field").get("/v1/budget-alerts").status_code == 403


# ============================================================================= 5. field daily log
def test_field_daily_log_append_dedupe_and_field_only(login):
    with db() as s:
        u = s.scalar(select(m.UserAccount).where(m.UserAccount.role == "field"))
        u.field_app_only = True
        s.commit()
        jid = active_job(s).id
    f = login("field")
    body = {"job_id": jid, "weather": "Rain", "crew_count": 5, "work_completed": "Set trusses on bldg B", "client_id": "q-1"}
    a = f.post("/v1/field/daily-log", json=body)
    assert a.status_code == 200, a.text
    b = f.post("/v1/field/daily-log", json=body)                      # offline re-send: not doubled
    assert b.status_code == 200
    c = f.post("/v1/field/daily-log", json={"job_id": jid, "work_completed": "Started sheathing", "crew_count": 6})
    log = f.get("/v1/field/daily-log", params={"job_id": jid}).json()
    assert log["weather"] == "Rain" and log["crew_count"] == 6
    assert log["work_completed"].count("Set trusses") == 1 and "Started sheathing" in log["work_completed"]
    assert c.status_code == 200
    assert f.get(f"/v1/jobs/{jid}/daily-logs").status_code == 403              # field-only: not the office routes
    assert f.get("/v1/ai/providers").status_code == 200                         # Ask AI is reachable from Calhoun Field


# ============================================================================= 6. Ask AI: confirm gate, permissions, no deletes, log
WRITE_WORDS = ("create", "log_", "add_", "approve", "void", "update", "record", "save", "finish", "finalize", "recalc", "reclass",
               "review_punch", "convert", "import", "set_", "draft_", "request_")


def test_every_write_tool_needs_confirmation_and_nothing_deletes():
    direct_writes = [n for n, sp in ai.TOOLS.items() if not sp.get("confirm") and n.startswith(WRITE_WORDS)
                     and n not in ("request_custom_render",)]
    assert direct_writes == [], direct_writes
    assert not [n for n in ai.TOOLS if re.search(r"delete|remove|purge|wipe|destroy", n)]
    voids = {n for n in ai.TOOLS if n.startswith("void_")}
    assert voids and voids <= ai.DOUBLE_CONFIRM
    for n in ("finish_bank_rec", "finalize_payroll_run", "update_pay_app_status"):
        assert ai.TOOLS[n].get("finish") and ai.TOOLS[n].get("confirm")


def test_permissions_enforced_per_role(seeded):
    with db() as s:
        jid = active_job(s).id
        field, bk, sup, own = (principal(s, r) for r in ("field", "bookkeeper", "superintendent", "owner"))
        for p, tool, args in ((field, "create_commitment", {"job_id": jid, "vendor_name": "X", "original_amount": 1}),
                              (field, "finalize_payroll_run", {"run_id": 1}), (field, "match_bank_statement", {"statement_date": "2026-12-31"}),
                              (bk, "create_change_order", {"job_id": jid, "title": "x"}), (bk, "approve_po_change_order", {"pco_id": 1}),
                              (sup, "record_bank_fee", {"amount": -1}), (sup, "void_journal_entry", {"entry_id": 1}),
                              (field, "void_check", {"check_id": 1})):
            with pytest.raises(PermissionError):
                ai.run_tool(s, p, "grok", tool, args)
        assert "finalize_payroll_run" in ai.tools_for(bk) and "finish_bank_rec" in ai.tools_for(bk)
        assert "create_change_order" in ai.tools_for(own) and "save_daily_log" in ai.tools_for(field)
        # Calhoun Field (field-app-only) login: phone tools only
        fo = principal(s, "field", field_only=True)
        assert set(ai.tools_for(fo)) <= ai.FIELD_APP_TOOLS and "save_daily_log" in ai.tools_for(fo)
        with pytest.raises(PermissionError):
            ai.run_tool(s, fo, "grok", "list_jobs", {})


def test_confirm_gate_runs_only_after_confirm_and_logs_everything(seeded):
    from backend.services import commit_cos
    with db() as s:
        own = principal(s, "owner")
        jid = active_job(s).id
        ai.CUR_PROMPT.set("make a PO to Gulf Fire Protection for 5000")
        n0 = s.query(m.Commitment).count()
        out = ai.run_tool(s, own, "grok", "create_commitment", {"job_id": jid, "vendor_name": "Gulf Fire Protection LLC",
                                                                 "description": "sprinkler heads", "original_amount": 5000})
        s.commit()
        assert "pending" in out and s.query(m.Commitment).count() == n0                       # nothing yet
        card = out["pending"]["summary"] + (out["pending"].get("detail") or "")
        assert "Gulf Fire Protection" in card and "$5,000.00" in card and "Div 21" in card       # code suggested from the vendor
        r = ai.confirm_action(s, own, out["pending"]["action_id"], True)
        s.commit()
        assert r["status"] == "executed" and s.query(m.Commitment).count() == n0 + 1
        cmid = r["result"]["id"]
        # another user can't confirm someone else's card
        bk = principal(s, "bookkeeper")
        out2 = ai.run_tool(s, own, "grok", "create_po_change_order", {"commitment_id": cmid, "amount": 300, "description": "2 heads"})
        s.commit()
        from backend.services.operations import NotFoundError
        with pytest.raises(NotFoundError):
            ai.confirm_action(s, bk, out2["pending"]["action_id"], True)
        ai.confirm_action(s, own, out2["pending"]["action_id"], True)
        s.commit()
        pco = commit_cos.list_cos(s, own.company_id, commitment_id=cmid)[0]
        ap = ai.run_tool(s, own, "grok", "approve_po_change_order", {"pco_id": pco["id"]})
        ai.confirm_action(s, own, ap["pending"]["action_id"], True)
        s.commit()
        # void: needs TWO confirmations
        v = ai.run_tool(s, own, "grok", "void_po_change_order", {"pco_id": pco["id"], "note": "dup"})
        s.commit()
        first = ai.confirm_action(s, own, v["pending"]["action_id"], True)
        s.commit()
        assert first["status"] == "needs_second_confirmation" and first["pending"]["second"]
        assert commit_cos.get_co(s, own.company_id, pco["id"]).status == "approved"           # still not voided
        second = ai.confirm_action(s, own, first["pending"]["action_id"], True)
        s.commit()
        assert second["status"] == "executed" and commit_cos.get_co(s, own.company_id, pco["id"]).status == "void"
        kinds = [r.kind for r in s.scalars(select(m.AiActionLog).where(m.AiActionLog.company_id == own.company_id))]
        assert kinds.count("confirmed") >= 4 and "proposed" in kinds
        row = s.scalars(select(m.AiActionLog).where(m.AiActionLog.kind == "confirmed").order_by(m.AiActionLog.id)).first()
        assert row.prompt.startswith("make a PO") and row.user_name and row.record_ids


def test_cancel_and_spanish_cards(seeded):
    with db() as s:
        own = principal(s, "owner")
        jid = active_job(s).id
        ai.CUR_LANG.set("es")
        try:
            out = ai.run_tool(s, own, "grok", "save_daily_log", {"job_id": jid, "weather": "lluvia", "crew_count": 3,
                                                                  "work_completed": "colado de losa"})
            s.commit()
            txt = out["pending"]["summary"] + (out["pending"].get("detail") or "")
            assert "Bitácora" in txt and out["pending"]["params"]["weather"] == "Rain"
            r = ai.confirm_action(s, own, out["pending"]["action_id"], False)
            assert r["status"] == "cancelled"
        finally:
            ai.CUR_LANG.set("en")
        assert s.scalars(select(m.AiActionLog).where(m.AiActionLog.kind == "cancelled")).first() is not None


def test_bank_rec_through_chat_with_attachment_links_and_nav(login, monkeypatch):
    monkeypatch.setenv("XAI_API_KEY", "test-key")
    bk = login("bookkeeper")
    stmt = "Date,Description,Amount\n12/05/2026,SERVICE FEE,-12.50\n12/06/2026,INTEREST PAID,1.25\n"
    script = [
        {"choices": [{"message": {"role": "assistant", "content": None, "tool_calls": [
            {"id": "c1", "type": "function", "function": {"name": "match_bank_statement",
                                                         "arguments": json.dumps({"statement_date": "2026-12-31"})}}]}}]},
        {"choices": [{"message": {"role": "assistant", "content": None, "tool_calls": [
            {"id": "c2", "type": "function", "function": {"name": "record_bank_fee",
                                                         "arguments": json.dumps({"amount": -12.5, "entry_date": "2026-12-05",
                                                                                  "description": "SERVICE FEE"})}}]}}]},
        {"choices": [{"message": {"role": "assistant", "content": "Two lines are not in the books; I prepared the fee entry."}}]},
    ]
    seen = []

    def fake(url, headers, payload, timeout=60):
        seen.append(json.loads(json.dumps(payload)))
        return script.pop(0)
    monkeypatch.setattr(ai, "_http_post", fake)
    r = bk.post("/v1/ai/chat", json={"messages": [{"role": "user", "content": "reconcile this statement"}],
                                      "attachment": {"filename": "dec.csv", "text": stmt}})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["nav"] == {"tab": "accounting", "sub": "cash-rec"} and len(out["pending_actions"]) == 1
    assert "dec.csv" in seen[0]["messages"][-1]["content"]                       # the model was told about the file
    tool_msg = next(mm for mm in seen[1]["messages"] if mm.get("role") == "tool")
    assert "not_in_books" in tool_msg["content"] or "Not in the books" in tool_msg["content"] or "unmatched" in tool_msg["content"]
    c = bk.post("/v1/ai/confirm", json={"action_id": out["pending_actions"][0]["action_id"], "approve": True})
    assert c.status_code == 200 and c.json()["status"] == "executed"
    act = login("owner").get("/v1/ai/activity").json()["rows"]
    assert any(x["tool"] == "record_bank_fee" and x["kind"] == "confirmed" for x in act)
    assert any(x["tool"] == "match_bank_statement" and x["kind"] == "read" and "reconcile" in x["prompt"] for x in act)
    assert bk.get("/v1/ai/activity").status_code == 403                          # owners (audit.view) only


def test_payroll_finalize_card_shows_totals(seeded):
    with db() as s:
        bk = principal(s, "bookkeeper")
        out = ai.run_tool(s, bk, "grok", "create_payroll_run", {"period_start": "2026-11-30", "period_end": "2026-12-06",
                                                                 "check_date": "2026-12-11"})
        s.commit()
        r = ai.confirm_action(s, bk, out["pending"]["action_id"], True)
        s.commit()
        fin = ai.run_tool(s, bk, "grok", "finalize_payroll_run", {"run_id": r["result"]["id"]})
        s.commit()
        txt = fin["pending"]["summary"] + (fin["pending"].get("detail") or "")
        assert "FINALIZE" in txt and "gross" in txt and "net" in txt and fin["pending"]["finish"]
        assert s.get(m.PayrollRun, r["result"]["id"]).status == "draft"


# ============================================================================= cost coding
def test_cost_code_suggestions_and_vendor_learning(seeded):
    from backend.services import cost_coding as cc
    from backend.services import operations as ops
    with db() as s:
        cid = s.scalar(select(m.Company.id))
        cases = [("sprinkler heads and pipe", "Gulf Fire Protection", "21"), ("Hardie plank siding", "", "07"),
                 ("interior metal studs and drywall", "", "09"), ("dumpster swap", "Coast Roll-Off", "01"),
                 ("panel and breakers", "Bayou Electric", "26"), ("ready mix 3000 psi slab", "", "03"),
                 ("fire alarm panel", "", "28"), ("diesel fuel", "Murphy USA", "01")]
        for desc, vendor, want in cases:
            got = cc.suggest(s, cid, desc, vendor)
            assert got["csi_code"] == want, (desc, vendor, got)
            assert got["reason"]
        low = cc.suggest(s, cid, "misc", "")
        assert low["needs_confirmation"]
        cc.learn(s, cid, "Acme Odd Supply", "10", "Beth")
        cc.learn(s, cid, "Acme Odd Supply", "10", "Beth")
        got = cc.suggest(s, cid, "stuff", "ACME odd supply")
        assert got["csi_code"] == "10" and "2 times" in got["reason"]
        r = s.scalars(select(m.Receipt).where(m.Receipt.status == "pending")).first()
        ops.set_receipt_status(s, cid, r.id, "approved", "Owner", None, "api")
        assert cc.learned(s, cid, r.vendor).csi_code == r.csi_code
        rv = cc.review_job(s, cid, r.job_id)
        assert "possible_miscodes" in rv


# ============================================================================= knowledge base
def test_guide_covers_every_tab_and_sub_tab():
    html = (ROOT / "frontend" / "index.html").read_text()
    guide = (ROOT / "backend" / "knowledge" / "guide.md").read_text()
    tabs = set(re.findall(r'data-tab="([a-z]+)"', html))
    subs = set(re.findall(r'data-[a-z]+-sub="([a-z0-9-]+)"', html))
    missing = [f"tab:{t}" for t in tabs if f"[tab:{t}]" not in guide] + [f"sub:{x}" for x in subs if f"[sub:{x}]" not in guide]
    assert not missing, f"Add these screens to backend/knowledge/guide.md: {missing}"
    for tool in ("match_bank_statement", "record_bank_fee", "finish_bank_rec", "finalize_payroll_run"):
        assert tool in ai.TOOLS


def test_generated_knowledge_files_are_current():
    from backend.knowledge import build
    fresh = build.build(write=False)
    for name, txt in fresh.items():
        assert (ROOT / "backend" / "knowledge" / name).read_text() == txt, f"Run: python -m backend.knowledge.build ({name} is stale)"


EVAL = [  # (question, words that must be in one of the top-3 section titles)
    ("How do I import a bank statement?", "bank reconciliation"), ("What does Not in the books mean?", "bank reconciliation"),
    ("Where do I download the statement from my bank and which formats work?", "bank reconciliation"),
    ("What's the difference between Save and Finish on the bank rec?", "bank reconciliation"),
    ("¿Cómo concilio el estado de cuenta del banco?", "bank reconciliation"), ("What is retainage?", "retainage"),
    ("How is Mississippi contractor's tax figured?", "contractor's tax"), ("What is committed cost?", "committed cost"),
    ("How do I read the WIP schedule, over and under billing?", "wip"), ("What are G702 and G703?", "aia"),
    ("How do I run payroll?", "payroll"), ("When is the 941 due and what is on the worksheet?", "941"),
    ("How do I make a PO change order?", "commitments"), ("How do I approve a sub change order?", "change orders"),
    ("How do I do month-end close?", "month-end"), ("How do I set up a new job?", "new job"),
    ("How do I close out a job?", "closeout"), ("Where do I approve timesheets?", "timesheets"),
    ("How do field crews log receipts on their phone?", "calhoun field"), ("How do I fill out the daily log?", "daily log"),
    ("Where do I see budget alerts?", "dashboard"), ("How do I print checks to pay vendors?", "vendor payments"),
    ("How do I convert an estimate to a job?", "estimating"), ("What code is Hardie siding?", "07"),
    ("What code are interior metal studs?", "09"), ("What division are fire sprinklers?", "21"),
    ("Where do dumpsters and porta-johns go?", "01"), ("What is a cost type?", "cost types"),
    ("¿Qué es la retención?", "retainage"), ("¿Cómo registro mis horas?", "timesheets"),
    ("Who can see the assistant activity log?", "assistant"), ("How do I add a security group for a bookkeeper?", "signing in"),
]


def test_help_retrieval_eval():
    from backend.services import help_kb
    passed, fails = 0, []
    for q, want in EVAL:
        r = help_kb.search(q, k=3)
        titles = " | ".join(x["title"].lower() for x in r["results"])
        if r["found"] and want.lower() in titles:
            passed += 1
        else:
            fails.append((q, titles))
    assert passed / len(EVAL) >= 0.9, fails
    assert not help_kb.search("who won the super bowl in 1985")["found"]


def test_spanish_strings_for_new_ui():
    es = (ROOT / "frontend" / "i18n_dict.js").read_text()
    for phrase in ("Bank Charges", "Interest Income", "Budget alerts", "PO change orders", "How to import a bank statement",
                   "Assistant activity", "Daily log"):
        assert phrase in es, phrase
