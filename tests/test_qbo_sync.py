"""Phase 13 (v7.5.0): two-way, auto QuickBooks Online sync. Every Intuit HTTP call is mocked (qbo_client._http):
OAuth state / CSRF, token encryption + refresh, Chart of Accounts pull, paid-status pull, pushing receipts / sub draws
(with retainage) / timesheets / jobs, the JobTread double-entry guard, auto-sync on approval + fail-open, idempotency,
RBAC, startup migration and frontend wiring."""
import json
import time
import urllib.parse
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from backend import models as m
from backend.integrations import qbo_client as qc
from backend.services import qbo_sync

FRONTEND = Path(__file__).resolve().parent.parent / "frontend"
PW = {"owner": ("owner@demo.local", "Demo-Owner-2026"), "pm": ("pm@demo.local", "Demo-PM-2026"),
      "bookkeeper": ("bookkeeper@demo.local", "Demo-Books-2026"),
      "superintendent": ("super@demo.local", "Demo-Super-2026"), "field": ("field@demo.local", "Demo-Field-2026")}
CLIENT_SECRET = "qbo-test-client-secret-XYZ"
ACCESS, REFRESH = "ACCESS-TOKEN-PLAINTEXT-1", "REFRESH-TOKEN-PLAINTEXT-1"
ACCOUNTS = [
    {"Id": "10", "Name": "Job Materials", "AccountType": "Expense", "Classification": "Expense"},
    {"Id": "11", "Name": "Subcontractors", "AccountType": "Expense"},
    {"Id": "12", "Name": "Equipment Rental", "AccountType": "Expense"},
    {"Id": "13", "Name": "Job Labor", "AccountType": "Expense"},
    {"Id": "14", "Name": "Other Job Costs", "AccountType": "Expense"},
    {"Id": "20", "Name": "Retainage Payable", "AccountType": "Other Current Liability"},
    {"Id": "30", "Name": "Construction Income", "AccountType": "Income"},
    {"Id": "40", "Name": "Hancock Checking", "AccountType": "Bank"},
    {"Id": "41", "Name": "Petty Cash", "AccountType": "Bank"},
    {"Id": "50", "Name": "Company Amex", "AccountType": "Credit Card"},
    {"Id": "60", "Name": "Accounts Payable (A/P)", "AccountType": "Accounts Payable"},
]
MAPS = {"materials": "10", "subcontractors": "11", "equipment": "12", "labor": "13", "other_expense": "14",
        "retainage_payable": "20", "income": "30", "checking": "40", "petty_cash": "41", "credit_card": "50",
        "accounts_payable": "60"}


class FakeQbo:
    """Tiny in-memory Intuit: OAuth token endpoint, revoke, v3 query / create / companyinfo."""

    def __init__(self):
        self.store = {"Account": [dict(a, Active=True) for a in ACCOUNTS],
                      "Vendor": [{"Id": "700", "DisplayName": "Home Depot", "SyncToken": "0", "Active": True}],
                      "Customer": [{"Id": "800", "DisplayName": "SAMPLE Coastal Retail Partners", "SyncToken": "0", "Active": True}],
                      "Employee": [], "Purchase": [], "Bill": [], "TimeActivity": [], "Invoice": []}
        self.next_id = 1000
        self.calls = []
        self.token_calls = []
        self.revoked = []
        self.fail_creates = 0          # >0: that many creates answer 503
        self.unauthorized_once = False
        self.access = "ACCESS-2"

    def creates(self, entity):
        return [c for c in self.calls if c[0] == "POST" and c[1] == entity]

    def __call__(self, method, url, headers, body=None):
        if url.startswith(qc.TOKEN_URL):
            form = dict(urllib.parse.parse_qsl(body.decode()))
            self.token_calls.append(form["grant_type"])
            assert headers["Authorization"].startswith("Basic ")
            if form.get("code") == "bad" or form.get("refresh_token") == "dead":
                return 400, b'{"error":"invalid_grant"}'
            self.access = f"ACCESS-{len(self.token_calls) + 1}"
            return 200, json.dumps({"access_token": self.access if form["grant_type"] == "refresh_token" else ACCESS,
                                    "refresh_token": REFRESH if form["grant_type"] == "authorization_code" else "REFRESH-2",
                                    "expires_in": 3600}).encode()
        if url.startswith(qc.REVOKE_URL):
            self.revoked.append(json.loads(body)["token"])
            return 200, b"{}"
        u = urllib.parse.urlparse(url)
        assert u.path.startswith("/v3/company/9130/"), u.path
        assert urllib.parse.parse_qs(u.query)["minorversion"] == [qc.MINOR_VERSION]
        if self.unauthorized_once:
            self.unauthorized_once = False
            return 401, b'{"fault":{"error":[{"message":"AuthenticationFailed"}]}}'
        tail = u.path.split("/v3/company/9130/", 1)[1]
        if tail.startswith("companyinfo"):
            return 200, json.dumps({"CompanyInfo": {"CompanyName": "Calhoun & Co LLC"}}).encode()
        if tail == "query":
            sql = urllib.parse.parse_qs(u.query)["query"][0]
            self.calls.append(("GET", "query", sql))
            ent = sql.split(" from ")[1].split()[0]
            rows = list(self.store[ent])
            if " in (" in sql:
                ids = [x.strip().strip("'") for x in sql.split(" in (")[1].split(")")[0].split(",")]
                rows = [r for r in rows if str(r["Id"]) in ids]
            start = int(sql.split("STARTPOSITION ")[1].split()[0])
            size = int(sql.split("MAXRESULTS ")[1].split()[0])
            return 200, json.dumps({"QueryResponse": {ent: rows[start - 1:start - 1 + size]}}).encode()
        ent = {"purchase": "Purchase", "bill": "Bill", "timeactivity": "TimeActivity", "invoice": "Invoice",
               "customer": "Customer", "vendor": "Vendor", "employee": "Employee"}[tail]
        data = json.loads(body)
        self.calls.append(("POST", ent, data))
        if self.fail_creates > 0:
            self.fail_creates -= 1
            return 503, b'{"Fault":{"Error":[{"Message":"Service Unavailable","Detail":"try later"}]}}'
        self.next_id += 1
        row = {**data, "Id": str(self.next_id), "SyncToken": "0"}
        if ent in ("Bill", "Invoice"):
            row["Balance"] = sum(l["Amount"] for l in data["Line"])
        self.store[ent].append(row)
        return 200, json.dumps({ent: row}).encode()


@pytest.fixture()
def qbo(monkeypatch):
    monkeypatch.setenv("QBO_CLIENT_ID", "qbo-test-client-id")
    monkeypatch.setenv("QBO_CLIENT_SECRET", CLIENT_SECRET)
    monkeypatch.setenv("QBO_ENVIRONMENT", "sandbox")
    monkeypatch.setenv("QBO_AUTO_SYNC_INLINE", "1")
    monkeypatch.delenv("QBO_REDIRECT_URI", raising=False)
    monkeypatch.delenv("CONTRACTOR_OPS_SESSION_SECRET", raising=False)
    fake = FakeQbo()
    monkeypatch.setattr(qc, "_http", fake)
    return fake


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


def _db():
    from backend.database import SessionLocal
    return SessionLocal()


def connect(maps=MAPS, auto_sync=True, skip=True, expires_in=3600):
    with _db() as s:
        conn = qbo_sync.save_connection(s, 1, "9130", {"access_token": ACCESS, "refresh_token": REFRESH,
                                                       "expires_at": datetime.now(timezone.utc) + timedelta(seconds=expires_in)},
                                        "Calhoun & Co LLC", "sandbox", "Test")
        conn.accounts_cache_json = json.dumps([qbo_sync._account_row(a) for a in ACCOUNTS])
        conn.account_mappings_json = json.dumps(maps)
        conn.auto_sync, conn.skip_jobtread_bills = auto_sync, skip
        s.commit()


def add_jobtread_receipt(amount="1234.56"):
    with _db() as s:
        r = m.Receipt(company_id=1, job_id=1, csi_code="06", vendor="Gulf Lumber (JobTread)", receipt_date=date(2026, 12, 1),
                      amount=Decimal(amount), payment_method="vendor_account", status="approved",
                      external_ref="jobtread:bill:BILL9:06", jobtread_document_id="BILL9")
        s.add(r)
        s.commit()
        return r.id


def links(**kw):
    with _db() as s:
        q = select(m.QboEntityLink).where(m.QboEntityLink.company_id == 1)
        for k, v in kw.items():
            q = q.where(getattr(m.QboEntityLink, k) == v)
        return list(s.scalars(q))


# ----------------------------------------------------------------------------- OAuth state + token crypto
def test_state_is_signed_and_bound_to_company_user_and_time(qbo, env):
    st = qc.make_state(1, 7)
    assert qc.verify_state(st, 1, 7)["c"] == 1
    payload, sig = st.split(".")
    with pytest.raises(qc.QboError):
        qc.verify_state(payload + "." + sig[:-2] + "AA", 1, 7)              # tampered signature
    with pytest.raises(qc.QboError):
        qc.verify_state(st, 2, 7)                                        # other company
    with pytest.raises(qc.QboError):
        qc.verify_state(st, 1, 8)                                        # other login
    with pytest.raises(qc.QboError):
        qc.verify_state(st, 1, 7, max_age=-1)                            # expired
    with pytest.raises(qc.QboError):
        qc.verify_state("garbage", 1, 7)


def test_token_encryption_roundtrip_and_tamper(qbo, env, monkeypatch):
    blob = qc.encrypt_token(ACCESS)
    assert blob.startswith("v1:") and ACCESS not in blob and qc.decrypt_token(blob) == ACCESS
    assert qc.encrypt_token(ACCESS) != blob                               # random nonce
    bad = blob[:-4] + ("AAAA" if not blob.endswith("AAAA") else "BBBB")
    with pytest.raises(qc.QboAuthError):
        qc.decrypt_token(bad)
    monkeypatch.setenv("CONTRACTOR_OPS_SESSION_SECRET", "a-different-secret")
    with pytest.raises(qc.QboAuthError):                                  # key changed -> reconnect, never garbage
        qc.decrypt_token(blob)


def test_tokens_stored_encrypted_and_refreshed_when_expired(qbo, seeded):
    connect(expires_in=-10)
    with _db() as s:
        conn = qbo_sync.get_connection(s, 1)
        assert ACCESS not in conn.access_token_enc and REFRESH not in conn.refresh_token_enc
        api = qbo_sync.api_for(s, conn)
        api.accounts()
        assert qbo.token_calls == ["refresh_token"]
        s.commit()
    with _db() as s:
        conn = qbo_sync.get_connection(s, 1)
        assert qc.decrypt_token(conn.refresh_token_enc) == "REFRESH-2"       # rotated refresh token saved (encrypted)
        assert qc.decrypt_token(conn.access_token_enc) == qbo.access


def test_refresh_on_401_then_retry(qbo, seeded):
    connect()
    qbo.unauthorized_once = True
    with _db() as s:
        api = qbo_sync.api_for(s, qbo_sync.get_connection(s, 1))
        assert len(api.accounts()) == len(ACCOUNTS)
    assert qbo.token_calls == ["refresh_token"]


def test_dead_refresh_token_raises_auth_error(qbo, seeded):
    api = qc.QboApi("9130", None, "dead", None, "sandbox", qc.config())
    with pytest.raises(qc.QboAuthError):
        api.accounts()


# ----------------------------------------------------------------------------- connect / callback / status
def test_connect_callback_status_flow(qbo, login):
    o = login("owner")
    st = o.get("/v1/integrations/quickbooks/status").json()
    assert st["state"] == "ready" and st["label"] == "Ready to Connect" and not st["connected"]
    assert st["auto_sync"] is True and st["skip_jobtread_bills"] is True
    r = o.get("/v1/integrations/quickbooks/connect").json()
    url = urllib.parse.urlparse(r["authorize_url"])
    qs = urllib.parse.parse_qs(url.query)
    assert url.netloc == "appcenter.intuit.com" and qs["scope"] == [qc.SCOPE] and qs["client_id"] == ["qbo-test-client-id"]
    assert qs["redirect_uri"][0].endswith("/v1/integrations/quickbooks/callback") and r["redirect_uri"] == qs["redirect_uri"][0]
    state = qs["state"][0]
    bad = o.get("/v1/integrations/quickbooks/callback", params={"code": "c", "state": state + "x", "realmId": "9130"},
                follow_redirects=False)
    assert bad.status_code == 302 and "qbo=error" in bad.headers["location"]
    assert not o.get("/v1/integrations/quickbooks/status").json()["connected"]
    cb = o.get("/v1/integrations/quickbooks/callback", params={"code": "c", "state": state, "realmId": "9130"},
               follow_redirects=False)
    assert cb.status_code == 302 and cb.headers["location"] == "/?qbo=connected#setup"
    st = o.get("/v1/integrations/quickbooks/status").json()
    assert st["connected"] and st["state"] == "connected" and st["label"] == "Connected to Calhoun & Co LLC"
    assert st["environment"] == "sandbox" and {a["id"] for a in st["accounts"]} == {a["Id"] for a in ACCOUNTS}
    assert len(st["mapping_keys"]) == 11 and {k["label"] for k in st["mapping_keys"]} >= {"Retainage Payable", "Petty Cash", "Accounts Payable"}
    body = json.dumps(st)
    assert ACCESS not in body and REFRESH not in body and "token" not in body.lower()
    with _db() as s:
        assert s.scalar(select(func.count()).select_from(m.ExternalAccount).where(m.ExternalAccount.source == "quickbooks")) == 2


def test_not_configured(login, monkeypatch):
    for k in ("QBO_CLIENT_ID", "QBO_CLIENT_SECRET"):
        monkeypatch.delenv(k, raising=False)
    o = login("owner")
    st = o.get("/v1/integrations/quickbooks/status").json()
    assert st["state"] == "not_configured" and st["label"] == "Not Configured"
    assert o.get("/v1/integrations/quickbooks/connect").status_code == 409
    assert o.post("/v1/integrations/quickbooks/sync").status_code == 409


def test_settings_validation(qbo, login):
    o = login("owner")
    assert o.patch("/v1/integrations/quickbooks/settings", json={"auto_sync": False}).status_code == 409   # not connected
    connect(maps={})
    r = o.patch("/v1/integrations/quickbooks/settings", json={"account_mappings": {"materials": "999"}})
    assert r.status_code == 422
    assert o.patch("/v1/integrations/quickbooks/settings", json={"account_mappings": {"bogus": "10"}}).status_code == 422
    r = o.patch("/v1/integrations/quickbooks/settings", json={"auto_sync": False, "skip_jobtread_bills": True,
                                                             "account_mappings": {"materials": "10", "credit_card": "50"}})
    assert r.status_code == 200, r.text
    st = r.json()
    assert st["auto_sync"] is False and st["account_mappings"] == {"materials": "10", "credit_card": "50"}
    st = o.patch("/v1/integrations/quickbooks/settings", json={"account_mappings": {"credit_card": None}}).json()
    assert st["account_mappings"] == {"materials": "10"}


# ----------------------------------------------------------------------------- preview / sync / guard / idempotency
def test_preview_skips_jobtread_and_flags_missing_mappings(qbo, login):
    jt = add_jobtread_receipt()
    connect(maps={"materials": "10", "credit_card": "50"})
    o = login("bookkeeper")
    pv = o.post("/v1/integrations/quickbooks/preview").json()
    by = {(i["local_type"], i["local_id"]): i for i in pv["items"]}
    assert by[("receipt", jt)]["action"] == "skipped_jobtread"
    assert pv["counts"]["skipped_jobtread"] == 1 and pv["counts"]["missing_mapping"] >= 1
    assert any(i["local_type"] == "sub_draw" and i["action"] == "missing_mapping" and "Subcontractors" in i["detail"] for i in pv["items"])
    assert not qbo.calls                                                   # preview never talks to QBO


def test_full_two_way_sync_guard_and_idempotency(qbo, login):
    jt = add_jobtread_receipt()
    connect()
    o = login("owner")
    r = o.post("/v1/integrations/quickbooks/sync")
    assert r.status_code == 200, r.text
    r = r.json()
    with _db() as s:
        appr = list(s.scalars(select(m.Receipt).where(m.Receipt.status == "approved")))
        native = [x for x in appr if not qbo_sync.is_jobtread_receipt(x)]
        n_ts = s.scalar(select(func.count()).select_from(m.TimesheetEntry).where(m.TimesheetEntry.status == "approved"))
    assert r["pulled"]["accounts"] == len(ACCOUNTS) and r["counts"].get("error", 0) == 0, r["items"][:3]
    # DOUBLE-ENTRY GUARD: the JobTread bill never reaches QBO
    assert all("Gulf Lumber" not in json.dumps(c[2]) for c in qbo.calls if c[0] == "POST")
    assert links(local_type="receipt", local_id=jt)[0].status == "skipped_jobtread"
    assert r["counts"]["skipped_jobtread"] == 1
    purchases, bills = qbo.creates("Purchase"), qbo.creates("Bill")
    card = [p[2] for p in purchases if p[2]["PaymentType"] == "CreditCard"]
    assert card and all(p["AccountRef"] == {"value": "50"} for p in card)
    assert all(p["Line"][0]["AccountBasedExpenseLineDetail"]["AccountRef"] == {"value": "10"} for p in card)
    assert any(p[2]["PaymentType"] == "Check" and p[2]["AccountRef"] == {"value": "40"} for p in purchases)
    receipt_bills = [b[2] for b in bills if "receipt" in b[2]["PrivateNote"]]
    assert len(purchases) + len(receipt_bills) == len(native)
    assert all(b["APAccountRef"] == {"value": "60"} for b in receipt_bills)
    # sub draws (approved + paid) -> Bill with gross to Subcontractors and NEGATIVE retainage to Retainage Payable
    draw_bills = [b[2] for b in bills if "sub draw" in b[2]["PrivateNote"]]
    assert len(draw_bills) == 3
    with_ret = next(b for b in draw_bills if len(b["Line"]) == 2)
    gross, ret = with_ret["Line"]
    assert gross["AccountBasedExpenseLineDetail"]["AccountRef"] == {"value": "11"} and gross["Amount"] > 0
    assert ret["AccountBasedExpenseLineDetail"]["AccountRef"] == {"value": "20"} and ret["Amount"] < 0
    assert any(len(b["Line"]) == 1 for b in draw_bills)                    # no retainage -> no retainage line
    # timesheets -> TimeActivity linked to Employee + job customer
    tas = [t[2] for t in qbo.creates("TimeActivity")]
    assert len(tas) == n_ts and all(t["NameOf"] == "Employee" and t["CustomerRef"]["value"] for t in tas)
    # jobs -> customers: existing parent reused, jobs created as sub-customers under the client
    custs = [c[2] for c in qbo.creates("Customer")]
    assert {c["DisplayName"] for c in custs if c.get("Job")} == {"SAMPLE-2601 Biloxi", "SAMPLE-2602 Ocean"} or len([c for c in custs if c.get("Job")]) == 2
    assert all(c["DisplayName"] != "SAMPLE Coastal Retail Partners" for c in custs)
    assert any(c.get("ParentRef") == {"value": "800"} for c in custs)
    assert len(qbo.creates("Vendor")) >= 1 and not any(v[2]["DisplayName"] == "Home Depot" for v in qbo.creates("Vendor"))
    # idempotent: a second sync posts nothing new
    n_posts = len([c for c in qbo.calls if c[0] == "POST"])
    r2 = o.post("/v1/integrations/quickbooks/sync").json()
    assert len([c for c in qbo.calls if c[0] == "POST"]) == n_posts
    assert set(r2["counts"]) <= {"already_synced", "skipped_jobtread"}
    with _db() as s:
        dup = s.execute(select(m.QboEntityLink.local_type, m.QboEntityLink.local_id, func.count())
                        .group_by(m.QboEntityLink.local_type, m.QboEntityLink.local_id).having(func.count() > 1)).all()
        assert dup == []
    lg = o.get("/v1/integrations/quickbooks/logs").json()
    assert lg and {"synced", "skipped_jobtread"} <= {x["status"] for x in lg}
    assert o.get("/v1/integrations/quickbooks/logs", params={"status": "skipped_jobtread"}).json()[0]["local_id"] == jt


def test_guard_off_posts_jobtread_bill(qbo, seeded):
    jt = add_jobtread_receipt("77.00")
    connect(skip=False)
    with _db() as s:
        qbo_sync.sync(s, 1)
        s.commit()
    assert links(local_type="receipt", local_id=jt)[0].status == "synced"
    assert any("Gulf Lumber" in json.dumps(c[2]) for c in qbo.calls if c[0] == "POST")


def test_paid_status_pulled_back_from_qbo(qbo, seeded):
    connect()
    with _db() as s:
        qbo_sync.sync(s, 1)
        s.commit()
        ln = next(x for x in links(local_type="sub_draw") if s.get(m.SubcontractorDraw, x.local_id).status == "approved")
    for b in qbo.store["Bill"]:
        if b["Id"] == ln.qbo_id:
            b["Balance"] = 0
            b["SyncToken"] = "3"
    with _db() as s:
        res = qbo_sync.sync(s, 1)
        s.commit()
        assert res["pulled"]["marked_paid"] == 1 and res["pulled"]["bills_checked"] >= 1
        d = s.get(m.SubcontractorDraw, ln.local_id)
        assert d.status == "paid" and d.paid_at is not None
        ln2 = qbo_sync.get_link(s, 1, "sub_draw", d.id)
        assert ln2.detail == "Paid in QuickBooks Online" and ln2.qbo_sync_token == "3"


def test_missing_mapping_is_logged_not_posted(qbo, seeded):
    connect(maps={"materials": "10"})
    with _db() as s:
        res = qbo_sync.sync(s, 1)
        s.commit()
    assert res["counts"]["error"] >= 1 and not qbo.creates("Purchase") and not qbo.creates("Bill")
    assert any("Credit Card" in (x.detail or "") for x in links(status="error"))


# ----------------------------------------------------------------------------- auto-sync on approval (fail-open)
def _pending_receipt_id():
    with _db() as s:
        return s.scalar(select(m.Receipt.id).where(m.Receipt.status == "pending", m.Receipt.payment_method == "company_card"))


def test_auto_sync_on_receipt_approval(qbo, login):
    connect()
    rid = _pending_receipt_id()
    o = login("bookkeeper")
    r = o.post(f"/v1/receipts/{rid}/status", json={"status": "approved"})
    assert r.status_code == 200 and r.json()["status"] == "approved"
    ln = links(local_type="receipt", local_id=rid)
    assert ln and ln[0].status == "synced" and ln[0].qbo_entity_type == "Purchase"
    assert len(qbo.creates("Purchase")) == 1                               # only the approved record, not a full sync


def test_auto_sync_timesheet_and_draw_approval(qbo, login):
    connect()
    with _db() as s:
        tid = s.scalar(select(m.TimesheetEntry.id).where(m.TimesheetEntry.status == "pending"))
        did = s.scalar(select(m.SubcontractorDraw.id).where(m.SubcontractorDraw.status == "pending"))
    o = login("owner")
    assert o.post(f"/v1/timesheets/{tid}/status", json={"status": "approved"}).status_code == 200
    assert o.post(f"/v1/draws/{did}/status", json={"status": "approved"}).status_code == 200
    assert links(local_type="timesheet", local_id=tid)[0].qbo_entity_type == "TimeActivity"
    dl = links(local_type="sub_draw", local_id=did)[0]
    assert dl.status == "synced" and dl.qbo_entity_type == "Bill"
    bill = qbo.creates("Bill")[-1][2]
    assert bill["Line"][1]["Amount"] == -474.0 and bill["Line"][1]["AccountBasedExpenseLineDetail"]["AccountRef"] == {"value": "20"}


def test_auto_sync_fail_open_then_retry(qbo, login):
    connect()
    rid = _pending_receipt_id()
    qbo.fail_creates = 99                                                  # QuickBooks is down
    o = login("owner")
    r = o.post(f"/v1/receipts/{rid}/status", json={"status": "approved"})
    assert r.status_code == 200 and r.json()["status"] == "approved"      # approval still succeeds
    with _db() as s:
        assert s.get(m.Receipt, rid).status == "approved"
    ln = links(local_type="receipt", local_id=rid)[0]
    assert ln.status == "error" and "503" in ln.detail
    qbo.fail_creates = 0
    o.post("/v1/integrations/quickbooks/sync")
    assert links(local_type="receipt", local_id=rid)[0].status == "synced"


def test_auto_sync_survives_broken_connection(qbo, login):
    connect()
    with _db() as s:
        qbo_sync.get_connection(s, 1).refresh_token_enc = "v1:broken"
        qbo_sync.get_connection(s, 1).access_token_enc = "v1:broken"
        s.commit()
    rid = _pending_receipt_id()
    r = login("owner").post(f"/v1/receipts/{rid}/status", json={"status": "approved"})
    assert r.status_code == 200
    assert links(local_type="receipt", local_id=rid)[0].status == "error"
    with _db() as s:
        assert qbo_sync.get_connection(s, 1).last_error


def test_auto_sync_off_or_not_connected_does_nothing(qbo, login):
    rid = _pending_receipt_id()
    o = login("owner")
    assert o.post(f"/v1/receipts/{rid}/status", json={"status": "approved"}).status_code == 200   # no connection at all
    assert links() == [] and not qbo.calls
    connect(auto_sync=False)
    with _db() as s:
        tid = s.scalar(select(m.TimesheetEntry.id).where(m.TimesheetEntry.status == "pending"))
    assert o.post(f"/v1/timesheets/{tid}/status", json={"status": "approved"}).status_code == 200
    assert links() == [] and not qbo.calls


def test_rollback_drops_queued_auto_sync(qbo, seeded):
    connect()
    from backend.services import operations as ops
    rid = _pending_receipt_id()
    with _db() as s:
        ops.set_receipt_status(s, 1, rid, "approved", "Tester")
        s.rollback()
        assert qbo_sync._PENDING_KEY not in s.info
        s.commit()
    assert links() == [] and not qbo.calls


# ----------------------------------------------------------------------------- disconnect, RBAC, migration, frontend
def test_disconnect_revokes_and_keeps_history(qbo, login):
    connect()
    o = login("owner")
    o.post("/v1/integrations/quickbooks/sync")
    n_links = len(links())
    r = o.post("/v1/integrations/quickbooks/disconnect").json()
    assert r["disconnected"] and r["revoked"] and qbo.revoked == [REFRESH]
    assert not o.get("/v1/integrations/quickbooks/status").json()["connected"]
    assert len(links()) == n_links
    assert o.post("/v1/integrations/quickbooks/disconnect").status_code == 409


def test_quickbooks_rbac(qbo, login, seeded):
    connect()
    for role in ("owner", "bookkeeper"):
        c = login(role)
        assert c.get("/v1/integrations/quickbooks/status").status_code == 200, role
        assert c.post("/v1/integrations/quickbooks/preview").status_code == 200, role
        assert c.get("/v1/integrations/quickbooks/logs").status_code == 200, role
    for role in ("pm", "superintendent", "field"):
        c = login(role)
        for meth, path in (("get", "status"), ("get", "connect"), ("post", "preview"), ("post", "sync"),
                           ("post", "disconnect"), ("get", "logs"), ("patch", "settings")):
            kw = {"json": {}} if meth == "patch" else {}
            assert getattr(c, meth)(f"/v1/integrations/quickbooks/{path}", **kw).status_code == 403, (role, path)
    from backend.api.main import app
    with TestClient(app) as anon:
        assert anon.get("/v1/integrations/quickbooks/status").status_code == 401
        assert anon.get("/v1/integrations/quickbooks/callback?code=x&state=y&realmId=1", follow_redirects=False).status_code == 401


def test_subcontractor_role_blocked():
    from backend.auth import ROLE_PERMISSIONS
    assert "quickbooks.manage" in ROLE_PERMISSIONS["owner"] and "quickbooks.manage" in ROLE_PERMISSIONS["bookkeeper"]
    for role in ("pm", "superintendent", "field", "subcontractor"):
        assert "quickbooks.manage" not in ROLE_PERMISSIONS[role]


def test_startup_migration_creates_qbo_tables_without_data_loss(tmp_path, monkeypatch):
    from sqlalchemy import create_engine, inspect, text
    url = f"sqlite:///{tmp_path / 'old.db'}"
    eng = create_engine(url)
    with eng.begin() as c:
        c.execute(text("CREATE TABLE companies (id INTEGER PRIMARY KEY, name VARCHAR(200), state VARCHAR(2), settings JSON, created_at DATETIME)"))
        c.execute(text("INSERT INTO companies (id, name, state, settings) VALUES (1, 'Calhoun & Co', 'MS', '{}')"))
    eng.dispose()
    from backend.database import init_engine
    e2 = init_engine(url)
    insp = inspect(e2)
    assert insp.has_table("qbo_connections") and insp.has_table("qbo_entity_links")
    cols = {c["name"] for c in insp.get_columns("qbo_connections")}
    assert {"company_id", "realm_id", "access_token_enc", "refresh_token_enc", "token_expires_at", "auto_sync",
            "skip_jobtread_bills", "account_mappings_json", "accounts_cache_json", "last_synced_at", "last_error",
            "connected_by", "updated_at", "environment", "company_name"} <= cols
    assert "uq_qbo_entity_links_local" in {i["name"] for i in insp.get_indexes("qbo_entity_links")}
    init_engine(url)                                                       # idempotent second start
    with e2.connect() as c:
        assert c.execute(text("SELECT name FROM companies WHERE id = 1")).scalar() == "Calhoun & Co"


def test_csv_exports_unchanged(client):
    r = client.get("/v1/exports/quickbooks/1", params={"kind": "expenses"})
    assert r.status_code == 200 and r.text.startswith("Date,Vendor,Amount,Expense Account,Payment Account")
    assert client.get("/v1/exports/quickbooks/1", params={"kind": "sub_draws"}).text.startswith("Bill Date,Vendor")


def test_frontend_quickbooks_card():
    html = (FRONTEND / "index.html").read_text()
    assert 'id="qboCard" data-perm="quickbooks.manage"' in html and "QuickBooks Online Sync" in html
    assert html.index('id="jtCard"') < html.index('id="qboCard"')
    assert 'id="qboAuto" checked' in html and 'id="qboSkipJt" checked' in html and "double-posting" in html
    assert "Preview Sync" in html and "Sync Now" in html and "Save Settings" in html and "/quickbooks.js" in html
    js = (FRONTEND / "quickbooks.js").read_text()
    for frag in ("/v1/integrations/quickbooks/status", "/v1/integrations/quickbooks/connect", "/disconnect", "/settings",
                 "/logs", "skip_jobtread_bills", "auto_sync", "account_mappings", "Ready to Connect", "Not Configured", "Connected to "):
        assert frag in js, frag
    sw = (FRONTEND / "sw.js").read_text()
    assert "co-shell-v8.15.0" in sw and '"/quickbooks.js"' in sw


def test_version_750(client):
    from backend import __version__
    assert __version__ == "8.15.0" and client.get("/health").json()["version"] == "8.15.0"



# ----------------------------------------------------------------------------- v7.5.0 safe container start-up seed (PostgreSQL)
def test_seed_if_empty_never_wipes_existing_data(env, capsys):
    from backend.seed import database_is_empty, main
    assert database_is_empty()
    main(["--if-empty"])                                                   # brand-new DB -> demo data loaded
    with _db() as s:
        jobs = s.scalar(select(func.count()).select_from(m.Job))
        s.add(m.Job(company_id=1, job_number="5001", name="Ozerden Residence (#5001)", project_type="residential"))
        s.commit()
    assert jobs == 2 and not database_is_empty()
    main(["--if-empty"])                                                   # has data -> skipped, nothing wiped, exit 0
    assert "skipping the demo seed" in capsys.readouterr().out
    with _db() as s:
        assert s.scalar(select(func.count()).select_from(m.Job)) == 3


def test_dockerfile_seeds_only_empty_databases():
    df = (Path(__file__).resolve().parent.parent / "Dockerfile").read_text()
    assert "python -m backend.seed --if-empty" in df and "contractor_ops.db\\\" ]" not in df

