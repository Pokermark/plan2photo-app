"""User logins, sessions and role-based permissions.

- Passwords: salted scrypt (hashlib.scrypt, N=2^14, r=8, p=1, 32-byte key). Plain passwords are never stored.
- Sessions: random 256-bit token -> HTTP-only, SameSite=Lax cookie 'co_session' (web) or 'Authorization: Bearer'
  (scripts/phones). Only the SHA-256 of the token is stored; logout revokes it server-side.
- Service access: CONTRACTOR_OPS_API_KEY still works (acts as owner, any company via X-Company-Id) for MCP/automation.
- CONTRACTOR_OPS_AUTH_REQUIRED=false (local dev only) lets requests without a login act as 'owner'.

CLI:  python -m backend.auth create-user --email you@company.com --role owner [--company-id 1] [--employee-id 3]
"""
from __future__ import annotations

import argparse
import base64
import getpass
import hashlib
import hmac
import os
import secrets
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import models as m
from .services.operations import ConflictError, NotFoundError, ValidationError, audit, get_employee

SESSION_COOKIE = "co_session"
MIN_PASSWORD_LEN = 8

PERMISSIONS = {
    "costing.full": "Live job costing incl. contract values, change orders and margins",
    "costing.budget": "Job budgets, actuals and hours by division (no contract values / margins)",
    "jobs.view": "See job list (names / numbers)", "jobs.manage": "Create/edit jobs, budget lines, import estimates",
    "crew.view": "See crew names and roles (no pay rates)", "employees.rates": "See employees and burdened pay rates",
    "employees.manage": "Add/edit crew and rates", "users.manage": "Create/edit user logins",
    "receipts.submit": "Submit receipts", "receipts.view_all": "See everyone's receipts",
    "receipts.approve": "Approve / flag receipts", "timesheets.submit": "Log own hours",
    "timesheets.submit_any": "Log hours for any crew member", "timesheets.view_all": "See all crew time entries",
    "timesheets.approve": "Approve / flag timesheets", "labor_cost.view": "See labor $ and rate snapshots on entries",
    "approvals.view": "See the approval queue", "exports": "Download JobTread / QuickBooks exports",
    "change_orders.view": "See change orders", "change_orders.manage": "Create / edit / submit change orders",
    "change_orders.approve": "Approve / reject change orders", "subs.view": "See subcontracts and draws",
    "subs.manage": "Create / edit subcontracts", "draws.submit": "Log subcontractor draws / pay apps",
    "draws.approve": "Approve / flag / mark draws paid", "audit.view": "See the audit log",
    "companies.manage": "Create companies (platform admin / service key only)",
    "timeclock.use": "Clock in / out (yourself; any crew member if you can log hours for anyone)",
    "timeclock.view_all": "See everyone's time clock punches and who is clocked in (with GPS)",
    "subportal.use": "Subcontractor portal: own assigned jobs, upload COI / W-9 / invoices / photos (subcontractor logins only)",
    "integrations.manage": "Connect JobTread and run the read-only JobTread sync (owner only)",
    "photos.upload": "Job Photos: send in photos of the job from the field",
    "photos.view": "Job Photos: see photos (your own, or everyone's with photos.view_all)",
    "photos.view_all": "Job Photos: see every company photo (office roles)",
    "quickbooks.manage": "QuickBooks Online: connect, map accounts, preview and run the two-way sync (owner + bookkeeper)",
    "chat.use": "Team Chat: company / job channels, direct messages, photos and EN/ES translation (every role)",
    "accounting.manage": "Accounting: job cost ledger, commitments (POs / subs), progress billing, WIP and CSI sub-codes (owner, PM, bookkeeper)",
    "dailylogs.view": "Daily Field Logs: read logs and download the Weekly Owner Update PDF",
    "dailylogs.write": "Daily Field Logs: add / edit daily logs (owner, PM, superintendent, field)",
    "dailylogs.delete": "Daily Field Logs: delete a daily log (owner, PM, superintendent)",
    "schedule.view": "Job Schedule: see tasks, milestones and slip alerts",
    "schedule.manage": "Job Schedule: add / edit / complete / delete tasks and milestones (owner, PM, superintendent)",
    "rfis.view": "RFIs: see the job's RFI log and download RFI PDFs",
    "rfis.manage": "RFIs: add / edit / answer / delete RFIs (owner, PM, superintendent)",
    "submittals.view": "Submittals: see material submittals, review status and KPIs",
    "submittals.manage": "Submittals: add / edit / review / resubmit / delete submittals (owner, PM, superintendent)",
    "punch.view": "Punch Lists: see punch items, retainage release readiness and the Punch List PDF",
    "punch.write": "Punch Lists: add / edit punch items and move them up to Ready for Review (owner, PM, superintendent, field)",
    "punch.manage": "Punch Lists: final sign-off, reopen and delete punch items (owner, PM, superintendent)",
    "plans.view": "Plan Room: see drawing sheets, revision history and stamp status; open / download sheets",
    "plans.manage": "Plan Room: upload sheets / new revisions, update PE-stamp status, delete sheets (owner, PM, superintendent)",
    "renders.view": "Rendering tab: see a job's renderings, their log and download them",
    "renders.create": "Rendering tab: Make Draft and Approve & make Final (needs the Save right)",
    "takeoff.view": "On-Screen Takeoff: open plan PDFs and see a job's takeoff, totals and exports",
    "takeoff.edit": "On-Screen Takeoff: draw / edit measurements, scales, items and the assembly library, Send to Estimate (needs the Save right)",
    "estimates.manage": "Estimating tab: create / edit estimates and CSI takeoff lines, branded proposal PDFs (owner, PM, superintendent, bookkeeper) - no Accounting or QuickBooks access",
    "estimates.convert": "Estimating: convert an approved estimate into a live job budget (owner, PM, bookkeeper)",
    "estimates.import": "Estimate Import: import AI JSON / CSV, PlanSwift CSV and DXF CAD takeoffs into estimates (owner, PM, superintendent, bookkeeper)",
    # Phase 27 (v8.11.0): Sage 100 Contractor-style accounting areas + security
    "ap.view": "Accounts Payable: see commitments (POs / subcontracts) and payables",
    "ap.enter": "Accounts Payable: enter / edit commitments (POs / subcontracts) and payables",
    "ar.view": "Accounts Receivable: see progress billing (customer invoices / draws)",
    "ar.enter": "Accounts Receivable: enter / edit progress billing invoices",
    "gl.view": "General Ledger: chart of accounts, account inquiry, trial balance and journal list (read only)",
    "gl.journal": "General Ledger: 1-3 Journal Transactions - enter and post journal entries",
    "gl.accounts": "General Ledger: 1-7 Ledger Accounts and 1-8 General Ledger Setup - add / edit numbered accounts, ranges and posting accounts",
    "gl.periods": "General Ledger: 1-6 Period / Fiscal Year Management - close and reopen posting periods",
    "gl.void": "General Ledger: void (reverse) a journal transaction",
    "checks.view": "Cash: check register, vendor payments, bank reconciliations and 1099 reports (read only)",
    "checks.print": "Cash: 4-3 Vendor Payments and 1-1 Checks - write, print and reprint checks (needs the Print Checks right)",
    "checks.void": "Cash: void checks and paychecks (needs the Void right; cleared checks can't be voided)",
    "bankrec.manage": "Cash: 1-5 Bank Reconciliation - clear transactions, finish and reopen statements",
    "payroll.view": "Payroll: see payroll records",
    "payroll.enter": "Payroll: enter timecards and run payroll",
    "payroll.setup": "Payroll: 5-6 Payroll Setup - employee pay, W-4 / MS 89-350, direct deposit, tax tables; SSN exports",
    # Phase 32 (v8.16.0): Reports menu (numbers are this app's labels, not checked against Sage's report numbers)
    "reports.financial": "Reports: 1 General Ledger - balance sheet, income statement, trial balance and GL detail (owner, bookkeeper)",
    "reports.vendor": "Reports: 2 / 3 Receivables & Payables - AR / AP aging, vendor payment history, 1099 summary (owner, PM, bookkeeper)",
    "reports.jobcost": "Reports: 4 Job Cost - budget / actual / committed by job and CSI division, WIP schedule (owner, PM, bookkeeper)",
    "reports.print": "Reports: print and export PDF / CSV (needs the Print right)",
    "security.manage": "Security: 7-2-1 Security Groups, 7-2-2 User List groups and window / menu access (company administrators = owners only)",
}
_ALL = set(PERMISSIONS)
_GL_BOOKS = {"gl.view", "gl.journal", "gl.accounts", "gl.periods", "gl.void", "checks.view", "checks.print",
             "checks.void", "bankrec.manage", "payroll.view", "payroll.enter", "payroll.setup"}
_AP_AR = {"ap.view", "ap.enter", "ar.view", "ar.enter"}
_REPORTS = {"reports.financial", "reports.vendor", "reports.jobcost", "reports.print"}
ROLE_PERMISSIONS: dict[str, set[str]] = {
    "owner": _ALL - {"companies.manage", "subportal.use"},
    "pm": _ALL - {"companies.manage", "subportal.use", "integrations.manage", "quickbooks.manage", "security.manage"} - _GL_BOOKS - {"reports.financial"},
    "bookkeeper": {"costing.full", "costing.budget", "jobs.view", "crew.view", "employees.rates", "receipts.submit",
                   "receipts.view_all", "receipts.approve", "timesheets.view_all", "labor_cost.view", "approvals.view",
                   "exports", "change_orders.view", "subs.view", "draws.submit", "draws.approve", "timeclock.view_all", "chat.use",
                   "photos.upload", "photos.view", "photos.view_all", "quickbooks.manage", "accounting.manage",
                   "dailylogs.view", "schedule.view", "rfis.view", "submittals.view", "punch.view",
                   "plans.view", "estimates.import", "estimates.manage", "estimates.convert", "renders.view", "takeoff.view"} | _AP_AR | _GL_BOOKS | _REPORTS,
    "superintendent": {"costing.budget", "jobs.view", "crew.view", "receipts.submit", "receipts.view_all",
                       "timesheets.submit", "timesheets.submit_any", "timesheets.view_all", "subs.view", "draws.submit", "timeclock.use", "timeclock.view_all", "chat.use",
                       "photos.upload", "photos.view", "photos.view_all",
                       "dailylogs.view", "dailylogs.write", "dailylogs.delete", "schedule.view", "schedule.manage",
                       "rfis.view", "rfis.manage", "submittals.view", "submittals.manage", "punch.view", "punch.write", "punch.manage",
                       "plans.view", "plans.manage", "estimates.import", "estimates.manage", "renders.view", "takeoff.view"},
    "field": {"jobs.view", "receipts.submit", "timesheets.submit", "timeclock.use", "chat.use",
              "photos.upload", "photos.view", "dailylogs.view", "dailylogs.write", "schedule.view",
              "rfis.view", "submittals.view", "punch.view", "punch.write", "plans.view"},
    # Outside subcontractor: NOTHING internal (no jobs list, costing, pay, timesheets, time clock, Ask AI, All-Hands chat).
    # Every /v1 route outside /v1/subportal, /v1/chat and /v1/sub-docs is refused for this role (see api/main.py).
    "subcontractor": {"subportal.use", "chat.use"},
    # v8.30.0: outside tester (designer / realtor) - ONLY the rendering feature, on their own private projects.
    # Every other /v1 route is refused by tester_guard in api/main.py, whatever permissions a security group might grant.
    "tester": {"renders.view", "renders.create"},
}
INTERNAL_ROLES = ("owner", "pm", "bookkeeper", "superintendent", "field")


@dataclass
class Principal:
    kind: str                      # "user" | "service" | "dev"
    role: str
    company_id: Optional[int] = None
    user_id: Optional[int] = None
    employee_id: Optional[int] = None
    display_name: str = ""
    username: str = ""
    permissions: set[str] = field(default_factory=set)
    gl_sources: Optional[set[str]] = None          # Phase 27: Sage GL Transaction Source Security (None = every source)
    field_only: bool = False                       # Phase 28: Field App Only login - may only use the /field app routes
    must_change_credentials: bool = False          # v8.23.0: still on the temporary login - must set own password + PIN

    def can(self, *perms: str) -> bool:
        return any(p in self.permissions for p in perms)


def auth_required() -> bool:
    return os.environ.get("CONTRACTOR_OPS_AUTH_REQUIRED", "true").strip().lower() not in ("0", "false", "no", "off")


def session_ttl() -> timedelta:
    return timedelta(hours=float(os.environ.get("CONTRACTOR_OPS_SESSION_HOURS", str(24 * 14))))


def service_principal(company_id: Optional[int], kind: str = "service") -> Principal:
    return Principal(kind=kind, role="owner", company_id=company_id,
                     display_name="API service" if kind == "service" else "Local dev", permissions=set(_ALL))


# ----------------------------------------------------------------------------- passwords
def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    n, r, p = 2 ** 14, 8, 1
    dk = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=n, r=r, p=p, dklen=32, maxmem=64 * 1024 * 1024)
    return "$".join(["scrypt", str(n), str(r), str(p), base64.b64encode(salt).decode(), base64.b64encode(dk).decode()])


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, n, r, p, salt, dk = stored.split("$")
        if algo != "scrypt":
            return False
        want = base64.b64decode(dk)
        test = hashlib.scrypt(password.encode("utf-8"), salt=base64.b64decode(salt), n=int(n), r=int(r), p=int(p),
                              dklen=len(want), maxmem=64 * 1024 * 1024)
        return hmac.compare_digest(test, want)
    except Exception:
        return False


def _check_password(pw: str) -> None:
    if len(pw or "") < MIN_PASSWORD_LEN:
        raise ValidationError(f"Password must be at least {MIN_PASSWORD_LEN} characters")


# ----------------------------------------------------------------------------- Phase 10: 4-digit clock PIN
import re as _re  # noqa: E402

PIN_RE = _re.compile(r"^\d{4}$")
PIN_ITERATIONS = 200_000
PIN_MAX_FAILS = 5
PIN_LOCK_SECONDS = 15 * 60
_PIN_FAILS: dict[int, list[float]] = {}


def hash_pin(pin: str) -> str:
    """Salted PBKDF2-HMAC-SHA256 (per-record 16-byte salt). Format: pbkdf2_sha256$iterations$salt_b64$hash_b64."""
    if not isinstance(pin, str) or not PIN_RE.match(pin):
        raise ValidationError("The clock PIN must be exactly 4 digits")
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", pin.encode("utf-8"), salt, PIN_ITERATIONS, dklen=32)
    return "$".join(["pbkdf2_sha256", str(PIN_ITERATIONS), base64.b64encode(salt).decode(), base64.b64encode(dk).decode()])


def verify_pin(pin: Optional[str], stored: Optional[str]) -> bool:
    if not pin or not stored or not PIN_RE.match(str(pin)):
        return False
    try:
        algo, iters, salt, want = stored.split("$")
        if algo != "pbkdf2_sha256":
            return False
        dk = hashlib.pbkdf2_hmac("sha256", str(pin).encode("utf-8"), base64.b64decode(salt), int(iters), dklen=32)
        return hmac.compare_digest(dk, base64.b64decode(want))
    except (ValueError, TypeError):
        return False


def pin_locked(user_id: int) -> bool:
    now = time.time()
    fails = [t for t in _PIN_FAILS.get(user_id, []) if now - t < PIN_LOCK_SECONDS]
    _PIN_FAILS[user_id] = fails
    return len(fails) >= PIN_MAX_FAILS


def record_pin_failure(user_id: int) -> None:
    _PIN_FAILS.setdefault(user_id, []).append(time.time())


def clear_pin_failures(user_id: int) -> None:
    _PIN_FAILS.pop(user_id, None)


def set_clock_pin(session: Session, company_id: int, user_id: int, pin: Optional[str], by: Principal,
                  channel: str = "api") -> m.UserAccount:
    """Owner / PM (users.manage) set or clear (pin=None) a login's 4-digit clock PIN. Only an owner may touch an owner."""
    u = get_user(session, company_id, user_id)
    if u.role == "owner" and by.role != "owner":
        raise PermissionError("Only an owner can set an owner's clock PIN")
    if u.role == "subcontractor":
        raise ValidationError("Subcontractor portal logins do not use the time clock")
    if pin is None or str(pin).strip() == "":
        u.clock_pin_hash = None
        action = "user.clock_pin_clear"
    else:
        u.clock_pin_hash = hash_pin(str(pin).strip())
        action = "user.clock_pin_set"
    clear_pin_failures(u.id)
    session.flush()
    audit(session, company_id, action, "user_account", u.id, by.display_name or "API user", channel,
          {"username": u.username})                       # never the PIN
    return u


# ----------------------------------------------------------------------------- users
def serialize_user(u: m.UserAccount) -> dict:
    return {"id": u.id, "company_id": u.company_id, "username": u.username, "display_name": u.display_name,
            "role": u.role, "employee_id": u.employee_id, "employee_name": u.employee.name if u.employee else None,
            "active": u.active, "is_demo": u.is_demo, "has_clock_pin": bool(u.clock_pin_hash),
            "security_group_ids": u.security_group_ids, "field_app_override": u.field_app_only,
            "must_change_credentials": bool(getattr(u, "must_change_credentials", False)),
            "last_login_at": u.last_login_at.isoformat() if u.last_login_at else None}


def create_user(session: Session, company_id: int, *, username: str, password: Optional[str], role: str,
                display_name: str = "", employee_id: Optional[int] = None, is_demo: bool = False,
                actor: str = "system", channel: str = "api") -> m.UserAccount:
    uname = (username or "").strip().lower()
    if "@" not in uname or len(uname) < 5:
        raise ValidationError("Username must be an email address")
    if role not in m.USER_ROLES:
        raise ValidationError(f"role must be one of {', '.join(m.USER_ROLES)}")
    temporary = password is None or str(password).strip() == ""      # v8.23.0: blank = shared temporary login
    if not temporary:
        _check_password(password)
    if session.scalar(select(m.UserAccount.id).where(m.UserAccount.username == uname)):
        raise ConflictError(f"A login for {uname} already exists")
    emp = None
    if employee_id is not None:
        emp = get_employee(session, company_id, employee_id)       # 404 if other company
    if role == "field" and emp is None:
        raise ValidationError("Field logins must be linked to a crew member (employee_id) so they log their own hours")
    u = m.UserAccount(company_id=company_id, username=uname, display_name=(display_name or (emp.name if emp else uname)).strip()[:120],
                      password_hash=hash_password(password if not temporary else "x"), role=role, employee_id=emp.id if emp else None,
                      active=True, is_demo=is_demo)
    session.add(u)
    session.flush()
    if temporary:
        from .services import temp_login
        temp_login.apply_temporary(session, u)
        session.flush()
    audit(session, company_id, "user.create", "user_account", u.id, actor, channel,
          {"username": uname, "role": role, "employee_id": u.employee_id})
    return u


def get_user(session: Session, company_id: int, user_id: int) -> m.UserAccount:
    u = session.get(m.UserAccount, int(user_id))
    if u is None or u.company_id != company_id:
        raise NotFoundError(f"User {user_id} not found")
    return u


def list_users(session: Session, company_id: int) -> list[dict]:
    rows = session.scalars(select(m.UserAccount).where(m.UserAccount.company_id == company_id).order_by(m.UserAccount.username))
    return [serialize_user(u) for u in rows]


def update_user(session: Session, company_id: int, user_id: int, changes: dict, by: Principal,
                channel: str = "api") -> m.UserAccount:
    u = get_user(session, company_id, user_id)
    changes = {k: v for k, v in changes.items() if v is not None}
    if (u.role == "owner" or changes.get("role") == "owner") and by.role != "owner":
        raise PermissionError("Only an owner can create, promote or change owner logins")
    if "role" in changes:
        if changes["role"] not in m.USER_ROLES:
            raise ValidationError("invalid role")
        if by.user_id == u.id and changes["role"] != u.role:
            raise ValidationError("You cannot change your own role")
        if changes["role"] != u.role:
            u.security_group_ids = None       # Phase 27: the role is the template - back to its default security group
            u.field_app_only = None           # Phase 28: ... and back to the default Field App Only setting
        u.role = changes["role"]
    if "employee_id" in changes:
        u.employee_id = get_employee(session, company_id, changes["employee_id"]).id
    if u.role == "field" and u.employee_id is None:
        raise ValidationError("Field logins must be linked to a crew member")
    if "display_name" in changes:
        u.display_name = str(changes["display_name"]).strip()[:120]
    if "active" in changes:
        if by.user_id == u.id and not changes["active"]:
            raise ValidationError("You cannot deactivate your own login")
        u.active = bool(changes["active"])
        if not u.active:
            revoke_all(session, u.id)
    if "password" in changes:
        _check_password(changes["password"])
        u.password_hash = hash_password(changes["password"])
        from .services import temp_login
        # v8.23.0: an admin-chosen password ends a pending temporary login (unless it IS the temporary password)
        u.must_change_credentials = changes["password"] == temp_login.temp_password()
        revoke_all(session, u.id)
    session.flush()
    logged = {k: v for k, v in changes.items() if k != "password"}
    if "password" in changes:
        logged["password"] = "reset"
    audit(session, company_id, "user.update", "user_account", u.id, by.display_name, channel, logged)
    return u


# ----------------------------------------------------------------------------- sessions
_FAILS: dict[str, list[float]] = {}
MAX_FAILS, FAIL_WINDOW = 5, 600


class TooManyAttempts(Exception):
    pass


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def login(session: Session, username: str, password: str, user_agent: str = "") -> tuple[str, m.UserAccount]:
    uname = (username or "").strip().lower()
    now = time.time()
    fails = [t for t in _FAILS.get(uname, []) if now - t < FAIL_WINDOW]
    if len(fails) >= MAX_FAILS:
        raise TooManyAttempts("Too many failed sign-in attempts. Wait 10 minutes and try again.")
    u = session.scalar(select(m.UserAccount).where(m.UserAccount.username == uname))
    if u is None or not u.active or not verify_password(password or "", u.password_hash):
        _FAILS[uname] = fails + [now]
        raise PermissionError("Wrong email or password")
    _FAILS.pop(uname, None)
    return start_session(session, u, user_agent), u


def start_session(session: Session, u: m.UserAccount, user_agent: str = "", how: str = "password") -> str:
    """New server-side session for an already-verified user (login, or accepting an invite / reset link)."""
    token = secrets.token_urlsafe(32)
    now_dt = datetime.now(timezone.utc)
    session.add(m.UserSession(company_id=u.company_id, user_id=u.id, token_hash=_hash_token(token),
                              expires_at=now_dt + session_ttl(), user_agent=(user_agent or "")[:200]))
    u.last_login_at = now_dt
    session.flush()
    audit(session, u.company_id, "auth.login", "user_account", u.id, u.display_name, "web", {"username": u.username, "via": how})
    return token


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def principal_for_user(u: m.UserAccount) -> Principal:
    """Phase 27: permissions come from the login's Sage-style security groups (Group 1-5) and the window / menu / command
    access table (services/security.py). Defaults reproduce ROLE_PERMISSIONS exactly, so nobody's access changes."""
    from sqlalchemy.orm import object_session
    from .services import security
    sess = object_session(u)
    perms = security.effective_permissions(sess, u) if sess is not None else set(ROLE_PERMISSIONS[u.role])
    p = Principal(kind="user", role=u.role, company_id=u.company_id, user_id=u.id, employee_id=u.employee_id,
                  display_name=u.display_name, username=u.username, permissions=perms)
    if sess is not None:
        p.gl_sources = security.gl_sources_for(sess, u)
        p.field_only = security.is_field_only(sess, u)
    p.must_change_credentials = bool(getattr(u, "must_change_credentials", False))
    return p


def principal_from_token(session: Session, token: str) -> Optional[Principal]:
    if not token:
        return None
    s = session.scalar(select(m.UserSession).where(m.UserSession.token_hash == _hash_token(token)))
    if s is None or s.revoked_at is not None or _aware(s.expires_at) < datetime.now(timezone.utc):
        return None
    u = s.user
    if u is None or not u.active:
        return None
    return principal_for_user(u)


def logout(session: Session, token: str) -> bool:
    s = session.scalar(select(m.UserSession).where(m.UserSession.token_hash == _hash_token(token or "")))
    if s and s.revoked_at is None:
        s.revoked_at = datetime.now(timezone.utc)
        session.flush()
        return True
    return False


def revoke_all(session: Session, user_id: int) -> None:
    now = datetime.now(timezone.utc)
    for s in session.scalars(select(m.UserSession).where(m.UserSession.user_id == user_id, m.UserSession.revoked_at.is_(None))):
        s.revoked_at = now


def describe(p: Principal) -> dict:
    return {"kind": p.kind, "role": p.role, "company_id": p.company_id, "user_id": p.user_id,
            "employee_id": p.employee_id, "display_name": p.display_name, "username": p.username,
            "permissions": sorted(p.permissions), "is_company_admin": p.kind != "user" or p.role == "owner",
            "gl_sources": sorted(p.gl_sources) if p.gl_sources is not None else None,
            "field_app_only": bool(p.field_only),
            "must_change_credentials": bool(getattr(p, "must_change_credentials", False))}


# ----------------------------------------------------------------------------- CLI
def main(argv: Optional[list[str]] = None) -> None:
    from .database import SessionLocal, init_engine
    from .services.operations import resolve_company_id
    ap = argparse.ArgumentParser(description="Contractor Ops user admin")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("create-user")
    c.add_argument("--email", required=True)
    c.add_argument("--role", required=True, choices=m.USER_ROLES)
    c.add_argument("--name", default="")
    c.add_argument("--company-id", type=int, default=None)
    c.add_argument("--employee-id", type=int, default=None)
    c.add_argument("--password", default=None, help="omit to be prompted")
    a = ap.parse_args(argv)
    init_engine()
    pw = a.password or getpass.getpass("Password (min 8 chars): ")
    with SessionLocal() as s:
        cid = resolve_company_id(s, a.company_id)
        u = create_user(s, cid, username=a.email, password=pw, role=a.role, display_name=a.name,
                        employee_id=a.employee_id, actor="cli", channel="cli")
        s.commit()
        print(f"Created {u.role} login {u.username} (user #{u.id}, company #{cid})")


if __name__ == "__main__":
    main(sys.argv[1:])
