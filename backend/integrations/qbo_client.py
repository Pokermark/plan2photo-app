"""Phase 13 (v7.5.0): QuickBooks Online OAuth 2.0 + v3 REST client (stdlib only - urllib + hmac).

Configuration (environment variables, never logged or returned by the API):
  QBO_CLIENT_ID, QBO_CLIENT_SECRET    Intuit developer app keys (developer.intuit.com -> your app -> Keys & credentials)
  QBO_REDIRECT_URI                    optional; default {public origin}/v1/integrations/quickbooks/callback
  QBO_ENVIRONMENT                     production (default) | sandbox

Tokens are stored encrypted (encrypt_token / decrypt_token): a stdlib authenticated stream cipher
(HMAC-SHA256 counter-mode keystream + HMAC-SHA256 tag, encrypt-then-MAC) keyed from CONTRACTOR_OPS_SESSION_SECRET,
QBO_TOKEN_KEY or (fallback) QBO_CLIENT_SECRET, so raw OAuth tokens never sit in the database as plaintext.
The OAuth 'state' is HMAC-signed (company_id, user_id, timestamp, nonce) to stop CSRF / login-swap attacks.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Optional

AUTHORIZE_URL = "https://appcenter.intuit.com/connect/oauth2"
TOKEN_URL = "https://oauth.platform.intuit.com/oauth2/v1/tokens/bearer"
REVOKE_URL = "https://developer.api.intuit.com/v2/oauth2/tokens/revoke"
API_BASE = {"production": "https://quickbooks.api.intuit.com", "sandbox": "https://sandbox-quickbooks.api.intuit.com"}
SCOPE = "com.intuit.quickbooks.accounting"
MINOR_VERSION = "75"
CALLBACK_PATH = "/v1/integrations/quickbooks/callback"
STATE_MAX_AGE = 15 * 60
TIMEOUT = 20


class QboError(Exception):
    def __init__(self, message: str, status: Optional[int] = None):
        super().__init__(message)
        self.status = status


class QboNotConfigured(QboError):
    pass


class QboAuthError(QboError):
    """The connection's tokens no longer work (revoked / expired refresh token) - reconnect needed."""


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


# ----------------------------------------------------------------------------- config
class QboConfig:
    def __init__(self) -> None:
        self.client_id = (os.environ.get("QBO_CLIENT_ID") or "").strip()
        self.client_secret = (os.environ.get("QBO_CLIENT_SECRET") or "").strip()
        self.redirect_uri = (os.environ.get("QBO_REDIRECT_URI") or "").strip()
        env = (os.environ.get("QBO_ENVIRONMENT") or "production").strip().lower()
        self.environment = env if env in API_BASE else "production"

    @property
    def configured(self) -> bool:
        return bool(self.client_id and self.client_secret)

    def redirect_for(self, origin: str) -> str:
        return self.redirect_uri or (origin.rstrip("/") + CALLBACK_PATH)

    def require(self) -> "QboConfig":
        if not self.configured:
            raise QboNotConfigured("QuickBooks Online is not configured: set QBO_CLIENT_ID and QBO_CLIENT_SECRET on the server")
        return self


def config() -> QboConfig:
    return QboConfig()


# ----------------------------------------------------------------------------- secrets: token encryption + signed state
def _master_secret() -> bytes:
    for k in ("CONTRACTOR_OPS_SESSION_SECRET", "QBO_TOKEN_KEY", "QBO_CLIENT_SECRET"):
        v = (os.environ.get(k) or "").strip()
        if v:
            return v.encode("utf-8")
    raise QboNotConfigured("No encryption secret: set CONTRACTOR_OPS_SESSION_SECRET (or QBO_CLIENT_SECRET)")


def _subkey(label: str) -> bytes:
    return hmac.new(_master_secret(), b"contractor-ops/qbo/" + label.encode(), hashlib.sha256).digest()


def _keystream(key: bytes, nonce: bytes, n: int) -> bytes:
    out, ctr = bytearray(), 0
    while len(out) < n:
        out += hmac.new(key, nonce + ctr.to_bytes(8, "big"), hashlib.sha256).digest()
        ctr += 1
    return bytes(out[:n])


def encrypt_token(plain: Optional[str]) -> Optional[str]:
    if plain is None:
        return None
    data = plain.encode("utf-8")
    nonce = secrets.token_bytes(16)
    ct = bytes(a ^ b for a, b in zip(data, _keystream(_subkey("enc"), nonce, len(data))))
    tag = hmac.new(_subkey("mac"), b"v1" + nonce + ct, hashlib.sha256).digest()
    return "v1:" + base64.urlsafe_b64encode(nonce + ct + tag).decode("ascii")


def decrypt_token(blob: Optional[str]) -> Optional[str]:
    if not blob:
        return None
    if not blob.startswith("v1:"):
        raise QboAuthError("Stored QuickBooks token has an unknown format - reconnect QuickBooks")
    raw = base64.urlsafe_b64decode(blob[3:].encode("ascii"))
    if len(raw) < 48:
        raise QboAuthError("Stored QuickBooks token is damaged - reconnect QuickBooks")
    nonce, ct, tag = raw[:16], raw[16:-32], raw[-32:]
    want = hmac.new(_subkey("mac"), b"v1" + nonce + ct, hashlib.sha256).digest()
    if not hmac.compare_digest(tag, want):
        raise QboAuthError("Stored QuickBooks token could not be decrypted (server secret changed?) - reconnect QuickBooks")
    return bytes(a ^ b for a, b in zip(ct, _keystream(_subkey("enc"), nonce, len(ct)))).decode("utf-8")


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).decode("ascii").rstrip("=")


def _unb64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def make_state(company_id: int, user_id: Optional[int]) -> str:
    payload = _b64(json.dumps({"c": int(company_id), "u": user_id, "t": int(time.time()), "n": secrets.token_hex(8)},
                              separators=(",", ":")).encode())
    sig = _b64(hmac.new(_subkey("state"), payload.encode(), hashlib.sha256).digest())
    return f"{payload}.{sig}"


def verify_state(state: str, company_id: int, user_id: Optional[int], max_age: int = STATE_MAX_AGE) -> dict:
    try:
        payload, sig = (state or "").split(".", 1)
        want = _b64(hmac.new(_subkey("state"), payload.encode(), hashlib.sha256).digest())
        if not hmac.compare_digest(sig, want):
            raise ValueError("bad signature")
        data = json.loads(_unb64(payload))
    except QboNotConfigured:
        raise
    except Exception:
        raise QboError("Invalid QuickBooks sign-in state (possible CSRF) - start Connect again", 400)
    if int(data.get("c", -1)) != int(company_id) or data.get("u") != user_id:
        raise QboError("This QuickBooks sign-in was started by a different login - start Connect again", 400)
    if time.time() - int(data.get("t", 0)) > max_age:
        raise QboError("The QuickBooks sign-in link expired - start Connect again", 400)
    return data


def authorize_url(cfg: QboConfig, state: str, redirect_uri: str) -> str:
    cfg.require()
    q = {"client_id": cfg.client_id, "response_type": "code", "scope": SCOPE, "redirect_uri": redirect_uri, "state": state}
    return AUTHORIZE_URL + "?" + urllib.parse.urlencode(q)


# ----------------------------------------------------------------------------- HTTP (one function so tests can mock it)
def _http(method: str, url: str, headers: dict, body: Optional[bytes] = None) -> tuple[int, bytes]:
    req = urllib.request.Request(url, data=body, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read() or b""
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise QboError(f"Could not reach QuickBooks Online ({type(exc).__name__})")


def _fault_message(status: int, raw: bytes) -> str:
    try:
        j = json.loads(raw or b"{}")
    except ValueError:
        return f"QuickBooks API error {status}"
    errs = ((j.get("Fault") or j.get("fault") or {}).get("Error") or (j.get("Fault") or j.get("fault") or {}).get("error") or [])
    if errs:
        e = errs[0]
        msg = " - ".join(str(x) for x in (e.get("Message") or e.get("message"), e.get("Detail") or e.get("detail")) if x)
        return f"QuickBooks API error {status}: {msg}"[:500]
    if j.get("error"):
        return f"QuickBooks OAuth error {status}: {j.get('error')}"[:300]       # e.g. invalid_grant (never echoes tokens)
    return f"QuickBooks API error {status}"


def _basic(cfg: QboConfig) -> str:
    return "Basic " + base64.b64encode(f"{cfg.client_id}:{cfg.client_secret}".encode()).decode()


def _token_call(cfg: QboConfig, form: dict) -> dict:
    cfg.require()
    status, raw = _http("POST", TOKEN_URL, {"Authorization": _basic(cfg), "Accept": "application/json",
                                            "Content-Type": "application/x-www-form-urlencoded"},
                        urllib.parse.urlencode(form).encode())
    if status != 200:
        msg = _fault_message(status, raw)
        raise (QboAuthError if status in (400, 401) else QboError)(msg, status)
    tok = json.loads(raw)
    return {"access_token": tok["access_token"], "refresh_token": tok.get("refresh_token") or form.get("refresh_token"),
            "expires_at": utcnow() + timedelta(seconds=int(tok.get("expires_in") or 3600) - 60)}


def exchange_code(cfg: QboConfig, code: str, redirect_uri: str) -> dict:
    return _token_call(cfg, {"grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri})


def refresh_tokens(cfg: QboConfig, refresh_token: str) -> dict:
    return _token_call(cfg, {"grant_type": "refresh_token", "refresh_token": refresh_token})


def revoke(cfg: QboConfig, token: str) -> bool:
    if not cfg.configured or not token:
        return False
    status, _ = _http("POST", REVOKE_URL, {"Authorization": _basic(cfg), "Accept": "application/json",
                                           "Content-Type": "application/json"}, json.dumps({"token": token}).encode())
    return status == 200


def q(value: str) -> str:
    """Quote a value for a QBO query string ('O\\'Neil')."""
    return "'" + str(value).replace("\\", "\\\\").replace("'", "\\'") + "'"


# ----------------------------------------------------------------------------- v3 REST API
class QboApi:
    """Talks to one realm. Refreshes the access token automatically when it is expired or on a 401, and hands new
    tokens to on_tokens(dict) so the caller can save them (encrypted)."""

    def __init__(self, realm_id: str, access_token: Optional[str], refresh_token: Optional[str],
                 expires_at: Optional[datetime] = None, environment: str = "production", cfg: Optional[QboConfig] = None,
                 on_tokens: Optional[Callable[[dict], None]] = None):
        self.realm_id = str(realm_id)
        self.access_token, self.refresh_token = access_token, refresh_token
        self.expires_at = expires_at
        self.environment = environment if environment in API_BASE else "production"
        self.cfg = cfg or config()
        self.on_tokens = on_tokens

    def _refresh(self) -> None:
        if not self.refresh_token:
            raise QboAuthError("QuickBooks connection has no refresh token - reconnect QuickBooks")
        tok = refresh_tokens(self.cfg, self.refresh_token)
        self.access_token, self.refresh_token, self.expires_at = tok["access_token"], tok["refresh_token"], tok["expires_at"]
        if self.on_tokens:
            self.on_tokens(tok)

    def _expired(self) -> bool:
        if not self.access_token:
            return True
        if self.expires_at is None:
            return False
        exp = self.expires_at if self.expires_at.tzinfo else self.expires_at.replace(tzinfo=timezone.utc)
        return exp <= utcnow()

    def request(self, method: str, path: str, params: Optional[dict] = None, body: Optional[dict] = None) -> dict:
        if self._expired():
            self._refresh()
        params = {**(params or {}), "minorversion": MINOR_VERSION}
        url = f"{API_BASE[self.environment]}/v3/company/{self.realm_id}/{path}?{urllib.parse.urlencode(params)}"
        data = json.dumps(body).encode() if body is not None else None
        for attempt in (1, 2):
            headers = {"Authorization": f"Bearer {self.access_token}", "Accept": "application/json"}
            if data is not None:
                headers["Content-Type"] = "application/json"
            status, raw = _http(method, url, headers, data)
            if status == 401 and attempt == 1:
                self._refresh()
                continue
            if status == 401:
                raise QboAuthError("QuickBooks rejected the connection (401) - reconnect QuickBooks", 401)
            if status >= 400:
                raise QboError(_fault_message(status, raw), status)
            return json.loads(raw or b"{}")
        raise QboError("QuickBooks request failed")          # pragma: no cover

    # ---- reads
    def query(self, sql: str, page_size: int = 1000, max_rows: int = 20000) -> list[dict]:
        out: list[dict] = []
        start = 1
        while True:
            res = self.request("GET", "query", {"query": f"{sql} STARTPOSITION {start} MAXRESULTS {page_size}"})
            qr = res.get("QueryResponse") or {}
            rows = next((v for k, v in qr.items() if isinstance(v, list)), [])
            out.extend(rows)
            if len(rows) < page_size or len(out) >= max_rows:
                return out
            start += page_size

    def company_info(self) -> dict:
        return (self.request("GET", f"companyinfo/{self.realm_id}").get("CompanyInfo") or {})

    def accounts(self) -> list[dict]:
        return self.query("select * from Account where Active = true")

    def vendors(self) -> list[dict]:
        return self.query("select * from Vendor")

    def customers(self) -> list[dict]:
        return self.query("select * from Customer")

    def employees(self) -> list[dict]:
        return self.query("select * from Employee")

    def _by_ids(self, entity: str, ids: list[str]) -> list[dict]:
        out = []
        for i in range(0, len(ids), 30):
            chunk = ", ".join(q(x) for x in ids[i:i + 30])
            out += self.query(f"select * from {entity} where Id in ({chunk})")
        return out

    def bills_by_ids(self, ids: list[str]) -> list[dict]:
        return self._by_ids("Bill", ids)

    def invoices_by_ids(self, ids: list[str]) -> list[dict]:
        return self._by_ids("Invoice", ids)

    # ---- writes
    def create(self, entity: str, body: dict) -> dict:
        res = self.request("POST", entity.lower(), body=body)
        return res.get(entity) or next((v for v in res.values() if isinstance(v, dict)), {})

    def update(self, entity: str, body: dict) -> dict:
        """Sparse update: body must carry Id + SyncToken."""
        return self.create(entity, {**body, "sparse": True})

    def create_customer(self, body: dict) -> dict:
        return self.create("Customer", body)

    def create_vendor(self, body: dict) -> dict:
        return self.create("Vendor", body)

    def create_employee(self, body: dict) -> dict:
        return self.create("Employee", body)

    def create_purchase(self, body: dict) -> dict:
        return self.create("Purchase", body)

    def create_bill(self, body: dict) -> dict:
        return self.create("Bill", body)

    def create_time_activity(self, body: dict) -> dict:
        return self.create("TimeActivity", body)

    def create_invoice(self, body: dict) -> dict:
        return self.create("Invoice", body)
