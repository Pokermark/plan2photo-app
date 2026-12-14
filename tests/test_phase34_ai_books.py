"""Phase 34 (v8.19.0): Ask AI runs the books for the bookkeeper - receipt / bill reader with a review list (nothing posts
without a person's approval), duplicate + low-confidence flags, reports on request with the Print right, AP lookups and
draft-only checks / vendor payments / journal entries. The AI is a fake: every figure asserted here either comes from the
fake document defined in this file or is read back from the app's own services - nothing is invented."""
import base64
import io
import json
from email.message import EmailMessage
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from backend.services import ai_assistant as ai

PW = {"owner": ("owner@demo.local", "Demo-Owner-2026"), "pm": ("pm@demo.local", "Demo-PM-2026"),
      "bookkeeper": ("bookkeeper@demo.local", "Demo-Books-2026"), "superintendent": ("super@demo.local", "Demo-Super-2026")}
FRONTEND = Path(__file__).resolve().parent.parent / "frontend"
PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8DwHwAFBQIAX8jx0gAAAABJRU5ErkJggg==")
PDF = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n"


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    for k in ("XAI_API_KEY", "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "CONTRACTOR_OPS_AI_MAX_PER_HOUR"):
        monkeypatch.delenv(k, raising=False)
    ai._RATE.clear()


@pytest.fixture()
def login(seeded, monkeypatch):
    monkeypatch.setenv("CONTRACTOR_OPS_AUTH_REQUIRED", "true")
    from backend.api.main import app
    clients = []

    def _login(role):
        c = TestClient(app)
        c.__enter__()
        clients.append(c)
        u, pw = PW[role]
        assert c.post("/v1/auth/login", json={"username": u, "password": pw}).status_code == 200
        return c
    yield _login
    for c in clients:
        c.__exit__(None, None, None)


def db():
    from backend.database import SessionLocal
    return SessionLocal()


def company_id(s):
    from backend import models as m
    return s.scalar(select(m.Company.id))


class FakeLLM:
    def __init__(self, monkeypatch, script):
        self.script, self.calls = list(script), []
        monkeypatch.setattr(ai, "_http_post", self)

    def __call__(self, url, headers, payload, timeout=60):
        self.calls.append({"url": url, "payload": json.loads(json.dumps(payload))})
        item = self.script.pop(0)
        return item(payload) if callable(item) else item


def an_json(obj):
    return {"content": [{"type": "text", "text": json.dumps(obj)}]}


def oa_tools(*calls):
    return {"choices": [{"message": {"role": "assistant", "content": None, "tool_calls": [
        {"id": f"c{i}", "type": "function", "function": {"name": n, "arguments": json.dumps(a)}} for i, (n, a) in enumerate(calls)]}}]}


def oa_text(t):
    return {"choices": [{"message": {"role": "assistant", "content": t}}]}


def seed_job_and_vendor():
    from backend import models as m
    with db() as s:
        j = s.scalars(select(m.Job).where(m.Job.status == "active").order_by(m.Job.id)).first()
        v = s.scalars(select(m.Vendor).where(m.Vendor.active.is_(True)).order_by(m.Vendor.id)).first()
        return {"job_id": j.id, "job_number": j.job_number, "job_name": j.name, "vendor": v.name if v else None}


def fake_bill(vendor, job_number, invoice="INV-1001", total="1250.40", sub="1170.00", tax="80.40"):
    """The document the fake AI 'reads'. These are fixture values; the tests check they flow through unchanged."""
    return {"document_type": "bill", "vendor": vendor, "date": "2026-12-01", "due_date": "2026-12-31",
            "invoice_number": invoice, "po_or_job": f"Job {job_number}",
            "line_items": [{"description": "2x4 studs lumber", "quantity": 100, "unit_price": "5.85", "amount": "585.00"},
                           {"description": "Plywood sheathing lumber", "quantity": 20, "unit_price": "29.25", "amount": "585.00"}],
            "subtotal": sub, "tax": tax, "total": total, "payment": "on_account",
            "confidence": {"vendor": 0.98, "date": 0.95, "invoice_number": 0.97, "total": 0.99, "line_items": 0.9}}


def upload(c, files, provider=None):
    data = {"provider": provider} if provider else {}
    return c.post("/v1/ai/documents", files=[("files", f) for f in files], data=data)


# ----------------------------------------------------------------------------- reader: no key, read, edit, post
def test_reader_without_key_fails_gracefully_and_saves_nothing(login):
    from backend import models as m
    bk = login("bookkeeper")
    r = upload(bk, [("r.png", PNG, "image/png")])
    assert r.status_code == 400
    msg = r.json()["detail"]
    assert "needs an AI key" in msg and "XAI_API_KEY" in msg and "ANTHROPIC_API_KEY" in msg and "Nothing was saved" in msg
    with db() as s:
        assert s.scalar(select(func.count(m.AiDocument.id))) == 0
    opts = bk.get("/v1/ai/documents").json()["options"]
    assert opts["reader_ready"] is False and opts["can_approve"] is True and opts["can_post_bills"] is True


def test_read_review_edit_and_post_a_bill(login, monkeypatch):
    from backend import models as m
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    sj = seed_job_and_vendor()
    doc = fake_bill(sj["vendor"] or "Gulf Coast Lumber", sj["job_number"])
    llm = FakeLLM(monkeypatch, [an_json(doc)])
    bk = login("bookkeeper")
    r = upload(bk, [("bill.png", PNG, "image/png")])
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["provider"] == "claude" and out["errors"] == []
    d = out["documents"][0]
    f = d["fields"]
    # the image went to the model as an image block; the read values flow through unchanged
    blocks = llm.calls[0]["payload"]["messages"][0]["content"]
    assert blocks[0]["type"] == "image" and blocks[0]["source"]["media_type"] == "image/png"
    assert f["invoice_number"] == doc["invoice_number"] and f["total"] == float(doc["total"]) and f["tax"] == float(doc["tax"])
    assert f["date"] == doc["date"] and f["due_date"] == doc["due_date"] and f["kind"] == "bill"
    assert f["payment_method"] == "vendor_account" and f["job_id"] == sj["job_id"] and f["job_reason"] == "job number on the document"
    if sj["vendor"]:
        assert f["vendor_match"] == "exact" and f["vendor"] == sj["vendor"]
    assert f["csi_code"] and len(f["line_items"]) == 2 and f["gl_account"]
    assert d["status"] == "review" and not d["has_duplicate"]
    with db() as s:                                       # nothing posted yet
        assert s.scalar(select(func.count(m.Receipt.id)).where(m.Receipt.invoice_number == doc["invoice_number"])) == 0
    # GL choices are the company's job cost accounts; picking one sets the cost type
    gl = bk.get("/v1/ai/documents").json()["options"]["gl"]
    sub_acct = next(g for g in gl if g["cost_type"] == "subcontract")
    e = bk.patch(f"/v1/ai/documents/{d['id']}", json={"gl_account": sub_acct["account"], "description": "Lumber for framing"})
    assert e.status_code == 200 and e.json()["fields"]["cost_type"] == "subcontract"
    p = bk.post("/v1/ai/documents/post", json={"ids": [d["id"]]}).json()
    assert p["posted"] == 1 and p["results"][0]["status"] == "approved" and p["results"][0]["kind"] == "bill"
    rid = p["results"][0]["receipt_id"]
    with db() as s:
        rc = s.get(m.Receipt, rid)
        assert rc.status == "approved" and rc.payment_method == "vendor_account" and str(rc.amount) == doc["total"]
        assert rc.invoice_number == doc["invoice_number"] and rc.due_date.isoformat() == doc["due_date"]
        assert rc.cost_type == "subcontract" and rc.ai_document_id == d["id"] and rc.file_path
        acts = [a.action for a in s.scalars(select(m.AuditLog).where(m.AuditLog.channel == "ai"))]
        assert {"ai.doc_read", "ai.doc_edit", "ai.doc_post"} <= set(acts)
    # the new bill is in what we owe that vendor, due on the bill's own due date (AP aging uses it too)
    with db() as s:
        from backend.services import aia_aging
        items = [i for i in aia_aging.ap_aging(s, company_id(s))["items"] if i.get("id") == rid or i.get("item_id") == rid]
    if items:
        assert items[0]["due_date"] == doc["due_date"]
    # posted rows leave the review list and cannot be posted twice
    assert all(x["id"] != d["id"] for x in bk.get("/v1/ai/documents").json()["documents"])
    again = bk.post("/v1/ai/documents/post", json={"ids": [d["id"]]}).json()
    assert again["posted"] == 0 and "already posted" in again["results"][0]["error"]


def test_duplicates_are_flagged_and_need_post_anyway(login, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    sj = seed_job_and_vendor()
    doc = fake_bill(sj["vendor"] or "Gulf Coast Lumber", sj["job_number"], invoice="INV-77")
    FakeLLM(monkeypatch, [{"choices": [{"message": {"content": json.dumps(doc)}}]}] * 2)
    bk = login("bookkeeper")
    first = upload(bk, [("a.png", PNG, "image/png")]).json()["documents"][0]
    assert bk.post("/v1/ai/documents/post", json={"ids": [first["id"]]}).json()["posted"] == 1
    second = upload(bk, [("b.png", PNG, "image/png")]).json()["documents"][0]
    assert second["has_duplicate"] and any("same vendor, invoice number and amount" in x["message"] for x in second["flags"])
    refused = bk.post("/v1/ai/documents/post", json={"ids": [second["id"]]}).json()
    assert refused["posted"] == 0 and "duplicate" in refused["results"][0]["error"]
    assert bk.patch(f"/v1/ai/documents/{second['id']}", json={"allow_duplicate": True}).status_code == 200
    assert bk.post("/v1/ai/documents/post", json={"ids": [second["id"]]}).json()["posted"] == 1


def test_low_confidence_and_math_flags(login, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    doc = fake_bill("Brand New Supply Co", "NO-SUCH-JOB", total="999.99")          # total != subtotal + tax
    doc["confidence"]["date"] = 0.4
    doc["po_or_job"] = None
    FakeLLM(monkeypatch, [an_json(doc)])
    bk = login("bookkeeper")
    d = upload(bk, [("c.png", PNG, "image/png")]).json()["documents"][0]
    msgs = " | ".join(x["message"] for x in d["flags"])
    assert "Date: the AI is not sure (40%)" in msgs and "does not equal the total" in msgs and "New vendor" in msgs
    assert "Pick a job" in msgs and "job_id" in d["needs_review"]
    p = bk.post("/v1/ai/documents/post", json={"ids": [d["id"]]}).json()
    assert p["posted"] == 0 and "needs: job" in p["results"][0]["error"]
    assert bk.post(f"/v1/ai/documents/{d['id']}/discard").json()["status"] == "discarded"


def test_pdf_and_forwarded_email(login, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    sj = seed_job_and_vendor()
    doc = fake_bill("Coast Electric Supply", sj["job_number"], invoice="E-5")
    llm = FakeLLM(monkeypatch, [an_json(doc), an_json(doc)])
    bk = login("bookkeeper")
    r = upload(bk, [("bill.pdf", PDF, "application/pdf")]).json()
    assert llm.calls[0]["payload"]["messages"][0]["content"][0]["type"] == "document"
    assert r["documents"][0]["mime"] == "application/pdf"
    msg = EmailMessage()
    msg["Subject"], msg["From"], msg["To"] = "Fwd: Invoice E-5", "vendor@example.com", "beth@example.com"
    msg.set_content("See attached invoice.")
    msg.add_attachment(PDF, maintype="application", subtype="pdf", filename="E-5.pdf")
    r2 = upload(bk, [("fwd.eml", msg.as_bytes(), "message/rfc822")]).json()
    d2 = r2["documents"][0]
    assert d2["source"] == "email" and d2["file_name"] == "E-5.pdf" and d2["email_subject"] == "Fwd: Invoice E-5"
    assert d2["has_duplicate"]                          # same vendor / invoice / amount as the PDF still on the review list
    f = bk.get(f"/v1/ai/documents/{d2['id']}/file")
    assert f.status_code == 200 and f.content[:4] == b"%PDF"
    bad = upload(bk, [("notes.txt", b"hello", "text/plain")]).json()
    assert bad["documents"] == [] and "Use a photo" in bad["errors"][0]["error"]


def test_rights_without_approve_or_ap_enter(login, monkeypatch):
    """Superintendent: may submit receipts but not approve them or enter AP bills; and sees only its own rows."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    sj = seed_job_and_vendor()
    bill = fake_bill("Delta Concrete", sj["job_number"], invoice="DC-1")
    rec = dict(bill, document_type="receipt", payment="card", invoice_number="R-9")
    FakeLLM(monkeypatch, [an_json(bill), an_json(rec)])
    su, bk = login("superintendent"), login("bookkeeper")
    d1 = upload(su, [("1.png", PNG, "image/png")]).json()["documents"][0]
    d2 = upload(su, [("2.png", PNG, "image/png")]).json()["documents"][0]
    res = {x["id"]: x for x in su.post("/v1/ai/documents/post", json={"ids": [d1["id"], d2["id"]]}).json()["results"]}
    assert res[d1["id"]]["ok"] is False and "Accounts Payable" in res[d1["id"]]["error"]
    assert res[d2["id"]]["ok"] is True and res[d2["id"]]["status"] == "pending"          # waits for approval
    assert any(x["id"] == d1["id"] for x in bk.get("/v1/ai/documents").json()["documents"])   # office sees everyone's rows


# ----------------------------------------------------------------------------- chat tools
def chat(c, *script_calls, monkeypatch, provider="chatgpt", text="ok"):
    monkeypatch.setenv("OPENAI_API_KEY", "k")
    llm = FakeLLM(monkeypatch, [oa_tools(*script_calls), oa_text(text)])
    r = c.post("/v1/ai/chat", json={"provider": provider, "messages": [{"role": "user", "content": "go"}]})
    assert r.status_code == 200, r.text
    return r.json(), llm


def tool_results(llm):
    return [json.loads(x["content"]) for x in llm.calls[-1]["payload"]["messages"] if x["role"] == "tool"]


def test_bookkeeper_tools_follow_permissions(login):
    tools = {r: set(login(r).get("/v1/ai/providers").json()["allowed_tools"]) for r in ("bookkeeper", "pm", "superintendent")}
    book = {"list_reports", "run_report", "find_vendors", "vendor_balance", "list_open_bills", "find_bills", "find_gl_accounts",
            "draft_vendor_payment", "draft_check", "draft_journal_entry"}
    assert book <= tools["bookkeeper"]
    assert {"run_report", "vendor_balance", "list_open_bills"} <= tools["pm"]
    assert not ({"find_gl_accounts", "draft_check", "draft_journal_entry", "draft_vendor_payment"} & tools["pm"])  # no GL / checks rights
    assert not (book & tools["superintendent"])


def test_run_report_card_matches_reports_menu_and_print_right(login, monkeypatch):
    bk = login("bookkeeper")
    j, llm = chat(bk, ("run_report", {"report": "ap-aging"}), monkeypatch=monkeypatch)
    card = j["reports"][0]
    direct = bk.get("/v1/reports/ap-aging").json()
    assert card["key"] == "ap-aging" and card["title"] == direct["title"] and card["summary"] == direct["summary"]
    assert card["can_print"] is True and card["row_count"] == len(direct["rows"])
    assert "_card" not in tool_results(llm)[0] and tool_results(llm)[0]["summary"] == direct["summary"]
    # take the Print right away from the bookkeeper's group: the card says no print
    owner = login("owner")
    g = next(x for x in owner.get("/v1/security").json()["groups"] if x.get("role_template") == "bookkeeper")
    assert owner.patch(f"/v1/security/groups/{g['id']}", json={"print": False}).status_code == 200
    bk2 = login("bookkeeper")
    j2, llm2 = chat(bk2, ("run_report", {"report": "ap-aging"}), monkeypatch=monkeypatch)
    assert j2["reports"][0]["can_print"] is False and "no Print right" in tool_results(llm2)[0]["shown_to_user"]
    assert bk2.get("/v1/reports/ap-aging/pdf").status_code == 403


def test_run_report_by_job_name_and_window_access(login, monkeypatch):
    sj = seed_job_and_vendor()
    bk = login("bookkeeper")
    j, _ = chat(bk, ("run_report", {"report": "job-cost-division", "job": sj["job_name"], "start": "2026-12-01",
                                    "end": "2026-12-31"}), monkeypatch=monkeypatch)
    card = j["reports"][0]
    assert card["params"]["job_id"] in (sj["job_id"], str(sj["job_id"]))
    direct = bk.get("/v1/reports/job-cost-division", params={"job_id": sj["job_id"], "start": "2026-12-01", "end": "2026-12-31"}).json()
    assert card["summary"] == direct["summary"]
    pm = login("pm")                                     # PM has no General Ledger reports window
    j2, llm2 = chat(pm, ("run_report", {"report": "income-statement"}), monkeypatch=monkeypatch)
    assert j2["reports"] == [] and "error" in tool_results(llm2)[0]


def test_vendor_balance_and_bills_due_match_open_items(login, monkeypatch):
    from backend.services import payables
    with db() as s:
        items = payables.open_items(s, company_id(s))
    if not items:
        pytest.skip("sample data has no open AP")
    payee = items[0]["payee"]
    expect = round(sum(i["open"] for i in items if i["payee"] == payee), 2)
    bk = login("bookkeeper")
    j, llm = chat(bk, ("vendor_balance", {"vendor": payee}), ("list_open_bills", {"due_to": "2099-12-31"}), monkeypatch=monkeypatch)
    vb, ob = tool_results(llm)
    assert vb["vendor"] == payee and vb["open_total"] == expect and vb["count"] == len([i for i in items if i["payee"] == payee])
    assert ob["open_total"] == round(sum(i["open"] for i in items if i["item_type"] != "retainage"), 2)
    from backend import models as m
    with db() as s:
        assert {"vendor_balance", "list_open_bills"} <= {a.detail.get("tool") for a in s.scalars(
            select(m.AuditLog).where(m.AuditLog.action == "ai.tool"))}


def test_draft_vendor_payment_waits_for_confirm(login, monkeypatch):
    from backend import models as m
    from backend.services import payables
    with db() as s:
        items = [i for i in payables.open_items(s, company_id(s)) if i["item_type"] != "retainage"]
        before = s.scalar(select(func.count(m.Disbursement.id)))
    if not items:
        pytest.skip("sample data has no open AP")
    it = items[0]
    bk = login("bookkeeper")
    j, _ = chat(bk, ("draft_vendor_payment", {"items": [{"item_type": it["item_type"], "item_id": it["item_id"]}]}),
                monkeypatch=monkeypatch)
    pa = j["pending_actions"][0]
    assert pa["tool"] == "draft_vendor_payment" and it["payee"] in pa["summary"] and "nothing is printed" in pa["summary"]
    with db() as s:
        assert s.scalar(select(func.count(m.Disbursement.id))) == before        # nothing saved yet
    r = bk.post("/v1/ai/confirm", json={"action_id": pa["action_id"], "approve": True}).json()
    assert r["status"] == "executed" and r["result"]["check_number"] is None and r["result"]["amount"] == it["open"]
    with db() as s:
        assert s.scalar(select(func.count(m.Disbursement.id))) == before + 1
        acts = {a.action for a in s.scalars(select(m.AuditLog).where(m.AuditLog.channel == "ai"))}
        assert {"ai.propose", "ai.confirm", "checks.create"} <= acts


def test_draft_journal_entry_and_cancel(login, monkeypatch):
    from backend import models as m
    with db() as s:
        cid = company_id(s)
        from backend.services import gl
        gl.ensure_gl(s, cid)
        s.commit()
        accts = {a.number: a for a in s.scalars(select(m.GlAccount).where(m.GlAccount.company_id == cid))}
        n_je = s.scalar(select(func.count(m.JournalEntry.id)).where(m.JournalEntry.source == "JE"))
    debit = next(n for n, a in sorted(accts.items()) if a.account_type in ("overhead_expense", "administrative_expense", "other_expense") and not a.dedicated)
    credit = next(n for n, a in sorted(accts.items()) if a.account_type == "cash" and not a.dedicated)
    bk = login("bookkeeper")
    lines = [{"account": debit, "debit": 10}, {"account": credit, "credit": 10}]
    j, _ = chat(bk, ("draft_journal_entry", {"entry_date": "2026-12-10", "description": "Test reclass", "lines": lines}),
                monkeypatch=monkeypatch)
    pa = j["pending_actions"][0]
    assert pa["tool"] == "draft_journal_entry" and "only when you confirm" in pa["summary"]
    bad, llm = chat(bk, ("draft_journal_entry", {"lines": [{"account": debit, "debit": 10}, {"account": credit, "credit": 9}]}),
                    monkeypatch=monkeypatch)
    assert bad["pending_actions"] == [] and "Out of balance" in tool_results(llm)[0]["error"]
    assert bk.post("/v1/ai/confirm", json={"action_id": pa["action_id"], "approve": True}).json()["status"] == "executed"
    with db() as s:
        assert s.scalar(select(func.count(m.JournalEntry.id)).where(m.JournalEntry.source == "JE")) == n_je + 1
    j3, _ = chat(bk, ("draft_journal_entry", {"lines": lines}), monkeypatch=monkeypatch)
    assert bk.post("/v1/ai/confirm", json={"action_id": j3["pending_actions"][0]["action_id"], "approve": False}).json()["status"] == "cancelled"
    with db() as s:
        assert s.scalar(select(func.count(m.JournalEntry.id)).where(m.JournalEntry.source == "JE")) == n_je + 1


def test_pm_cannot_force_gl_tools(login, monkeypatch):
    pm = login("pm")
    j, llm = chat(pm, ("draft_journal_entry", {"lines": []}), ("find_gl_accounts", {"q": "cash"}), monkeypatch=monkeypatch)
    assert set(j["blocked_tools"]) == {"draft_journal_entry", "find_gl_accounts"} and j["pending_actions"] == []


def test_render_hook_and_registry():
    from backend.services import ai_books
    assert callable(ai.register_tool) and "Rendering tab hook" in Path(ai.__file__).read_text()
    for name in ai_books.TOOLS:
        assert name in ai.TOOLS
    assert "draft_check" in ai.CONFIRM_TOOLS and "run_report" not in ai.CONFIRM_TOOLS


def test_frontend_and_spanish():
    js = (FRONTEND / "ai_drawer.js").read_text()
    for needle in ("Read receipts & bills", "/v1/ai/documents", "Approve & post", "Post anyway", "renderReport", "/csv?", "/pdf?"):
        assert needle in js, needle
    d = (FRONTEND / "i18n_dict.js").read_text()
    for en, es in (("Read receipts & bills", "Leer recibos y facturas"), ("Approve & post", "Aprobar y registrar"),
                   ("Post anyway", "Registrar de todos modos")):
        assert f'"{en}": "{es}"' in d
    assert "co-shell-v8.20.0" in (FRONTEND / "sw.js").read_text()
    # the queue Approve/Flag click handler must not grab the Ask AI buttons (Confirm / Cancel / Read receipts)
    app = (FRONTEND / "app.js").read_text()
    assert 'button[data-act="ts"], button[data-act="rc"]' in app and 'closest("button[data-act]")' not in app


def test_version_8_18_0(client):
    from backend import __version__
    assert __version__ == "8.20.0" and client.get("/health").json()["version"] == "8.20.0"


def test_mcp_report_and_open_payables(seeded):
    from mcp_server import server
    from backend.services import payables, reports
    from backend.auth import service_principal
    out = server.run_report("ap-aging")
    with db() as s:
        cid = company_id(s)
        ref = reports.run(s, cid, service_principal(cid), "ap-aging", {})
        items = payables.open_items(s, cid)
    assert out["title"] == ref["title"] and out["summary"] == ref["summary"]
    op = server.open_payables()
    assert op["count"] == len(items) and op["open_total"] == round(sum(i["open"] for i in items), 2)
